import json
import time
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from requests.adapters import BaseAdapter

from agente_trafego.config import Settings
from agente_trafego.integracoes.meta.cliente import ErroMeta, MetaAPI, converter_conta


class FakeGraph(BaseAdapter):
    """Responde como a Graph API, dentro do requests usado pelo SDK."""

    def __init__(self, rotas):
        super().__init__()
        self.rotas, self.chamadas = rotas, []

    def send(self, request, **kwargs):
        url = urlparse(request.url)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.chamadas.append((url.path, q))
        status, corpo = self.rotas(url.path, q)
        r = requests.Response()
        r.status_code, r._content, r.url, r.request = (
            status,
            json.dumps(corpo).encode(),
            request.url,
            request,
        )
        r.headers["Content-Type"] = "application/json"
        return r

    def close(self):
        pass


def conta(n, business=("111", "BM Luna")):
    d = {
        "id": f"act_{n}",
        "account_id": str(n),
        "name": f"Conta {n}",
        "account_status": 1,
        "currency": "BRL",
        "timezone_name": "America/Sao_Paulo",
    }
    if business:
        d["business"] = {"id": business[0], "name": business[1]}
    return d


def api_com(rotas, **settings):
    s = Settings(_env_file=None, **settings)
    api = MetaAPI("TOKEN-GESTOR", s)
    fake = FakeGraph(rotas)
    api.session.requests.mount("https://", fake)
    return api, fake


async def test_lista_todas_as_paginas():
    def rotas(path, q):
        assert path == "/v27.0/me/adaccounts"
        if q.get("after") == "C2":
            return 200, {"data": [conta(3)]}
        return 200, {
            "data": [conta(1), conta(2)],
            "paging": {
                "cursors": {"after": "C2"},
                "next": "https://graph.facebook.com/v27.0/me/adaccounts?after=C2",
            },
        }

    api, fake = api_com(rotas)
    contas = await api.listar_contas()
    assert [c.id for c in contas] == ["act_1", "act_2", "act_3"]
    assert contas[0].moeda == "BRL" and contas[0].business_nome == "BM Luna"
    assert fake.chamadas[0][1]["access_token"] == "TOKEN-GESTOR"
    assert "appsecret_proof" not in fake.chamadas[0][1]


async def test_assina_com_appsecret_proof_quando_configurado():
    api, fake = api_com(lambda p, q: (200, {"data": []}), meta_app_id="1", meta_app_secret="seg")
    await api.listar_contas()
    assert "appsecret_proof" in fake.chamadas[0][1]


async def test_token_invalido_vira_erro_meta():
    erro = {
        "error": {"message": "Error validating access token", "type": "OAuthException", "code": 190}
    }
    api, _ = api_com(lambda p, q: (400, erro))
    with pytest.raises(ErroMeta) as e:
        await api.listar_contas()
    assert e.value.token_invalido


async def test_debug_token_le_validade_e_permissoes():
    exp = int(time.time()) + 3600

    def rotas(path, q):
        assert path == "/v27.0/debug_token"
        assert q["input_token"] == "TOKEN-GESTOR" and q["access_token"] == "1|seg"
        assert "appsecret_proof" not in q
        return 200, {
            "data": {"is_valid": True, "user_id": "99", "expires_at": exp, "scopes": ["ads_read"]}
        }

    api, _ = api_com(rotas, meta_app_id="1", meta_app_secret="seg")
    # debug_token roda numa sessão própria (token do app): monta o fake nela também.
    import agente_trafego.integracoes.meta.cliente as mod

    original = mod.FacebookSession

    class SessaoComFake(original):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.requests.mount("https://", FakeGraph(rotas))

    mod.FacebookSession = SessaoComFake
    try:
        info = await api.inspecionar_token()
    finally:
        mod.FacebookSession = original
    assert info.usuario_id == "99"
    assert int(info.expira_em.timestamp()) == exp
    assert info.escopos_faltando == {"ads_management"}


async def test_sem_app_secret_valida_pelo_me():
    api, _ = api_com(lambda p, q: (200, {"id": "42"}))
    info = await api.inspecionar_token()
    assert info.usuario_id == "42" and info.escopos is None and info.expira_em is None


def test_converter_conta_sem_business_e_status_desconhecido():
    c = converter_conta({"id": "act_9", "account_status": 999})
    assert c.account_id == "9" and c.business_id is None and c.status == "status 999"
    assert c.situacao == "desativada"


@pytest.mark.parametrize(
    ("codigo", "situacao"),
    [
        (1, "ativa"),
        (201, "ativa"),
        (3, "pagamento_pendente"),
        (9, "pagamento_pendente"),
        (7, "em_analise"),
        (2, "desativada"),
        (101, "encerrada"),
    ],
)
def test_situacao_normalizada(codigo, situacao):
    assert converter_conta({"id": "act_1", "account_status": codigo}).situacao == situacao
