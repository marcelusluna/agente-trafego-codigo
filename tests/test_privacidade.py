import base64
import hashlib
import hmac
import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from agente_trafego import onboarding
from agente_trafego.canais.privacidade import ler_signed_request
from agente_trafego.config import Settings, get_settings
from agente_trafego.db.models import Conexao, PedidoExclusao, Plataforma, StatusConexao
from agente_trafego.db.session import get_session
from agente_trafego.main import app

SEGREDO = "segredo-do-app"


def assinar(dados: dict, segredo: str = SEGREDO) -> str:
    def b64(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).decode().rstrip("=")

    carga = b64(json.dumps(dados).encode())
    assinatura = hmac.new(segredo.encode(), carga.encode(), hashlib.sha256).digest()
    return f"{b64(assinatura)}.{carga}"


@pytest.fixture
async def cliente(session):
    async def _sessao():
        yield session

    settings = Settings(_env_file=None, meta_app_secret=SEGREDO, app_url_publica="https://luna.ex",
                        paginas_legais_publicadas=True, privacidade_email="privacidade@luna.ex")  # fmt: skip
    app.dependency_overrides.update({get_settings: lambda: settings, get_session: _sessao})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
async def conexao(session):
    usuario, _ = await onboarding.criar_espaco(session, "5527955556666", "Carla Dias")
    c = Conexao(organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
                plataforma=Plataforma.META, token_criptografado="x",
                status=StatusConexao.ATIVA, meta_usuario_id="998877")  # fmt: skip
    session.add(c)
    await session.flush()
    return c


def test_assinatura_conferida():
    sr = assinar({"algorithm": "HMAC-SHA256", "user_id": "1"})
    assert ler_signed_request(sr, SEGREDO)["user_id"] == "1"
    assert ler_signed_request(sr, "outro") is None
    assert ler_signed_request("lixo", SEGREDO) is None


async def test_paginas_publicas(cliente):
    r = await cliente.get("/privacidade")
    assert r.status_code == 200 and "privacidade@luna.ex" in r.text and "<h2>" in r.text
    r = await cliente.get("/exclusao-de-dados?codigo=naoexiste")
    assert "Não encontramos" in r.text


async def test_paginas_ficam_fechadas_ate_revisao(session):
    async def _sessao():
        yield session

    app.dependency_overrides.update({get_settings: lambda: Settings(_env_file=None),
                                     get_session: _sessao})  # fmt: skip
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/privacidade")).status_code == 404
    app.dependency_overrides.clear()


async def test_desautorizar_desconecta(cliente, conexao, session):
    sr = assinar({"algorithm": "HMAC-SHA256", "user_id": "998877"})
    r = await cliente.post("/conexao/meta/desautorizar", data={"signed_request": sr})
    assert r.status_code == 200
    await session.refresh(conexao)
    assert conexao.status == StatusConexao.DESCONECTADA and conexao.token_criptografado == ""


async def test_exclusao_apaga_e_devolve_codigo(cliente, conexao, session):
    sr = assinar({"algorithm": "HMAC-SHA256", "user_id": "998877"})
    r = await cliente.post("/conexao/meta/exclusao", data={"signed_request": sr})
    corpo = r.json()
    assert corpo["url"].startswith("https://luna.ex/exclusao-de-dados?codigo=")
    assert await session.scalar(select(Conexao).where(Conexao.meta_usuario_id == "998877")) is None
    pedido = await session.get(PedidoExclusao, corpo["confirmation_code"])
    assert pedido.conexoes_removidas == 1
    r = await cliente.get(f"/exclusao-de-dados?codigo={corpo['confirmation_code']}")
    assert "concluído" in r.text


async def test_assinatura_falsa_recusada(cliente, conexao):
    sr = assinar({"algorithm": "HMAC-SHA256", "user_id": "998877"}, segredo="falso")
    r = await cliente.post("/conexao/meta/exclusao", data={"signed_request": sr})
    assert r.status_code == 400


@pytest.mark.parametrize("caminho", ["/privacidade", "/exclusao-de-dados"])
async def test_paginas_legais_respondem_a_head(cliente, caminho):
    # O validador de URL da Meta confere a página com HEAD antes de aceitar.
    resposta = await cliente.head(caminho)
    assert resposta.status_code == 200
