"""Entrada pelo WhatsApp e conexão do Facebook (Etapa 6): link de uso único que vence em
15 minutos, troca do código pelo token, contas gravadas e boas-vindas com os números."""

import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from test_meta_conexao import FakeMeta, conta
from test_webhook import _SessaoCompartilhada

from agente_trafego import onboarding
from agente_trafego.canais import conexao as rotas
from agente_trafego.canais.whatsapp.cliente import get_whatsapp
from agente_trafego.config import Settings, get_settings
from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.models import Conexao, LinkConexao, StatusConexao
from agente_trafego.db.session import get_session, get_sessionmaker
from agente_trafego.integracoes import base
from agente_trafego.integracoes.meta import oauth
from agente_trafego.integracoes.meta.cliente import ErroMeta, get_fabrica_meta
from agente_trafego.main import app
from agente_trafego.seguranca.cripto import CifradorLocal, get_cifrador

AGORA = datetime(2026, 12, 10, 15, tzinfo=UTC)
SETTINGS = Settings(_env_file=None, app_url_publica="https://luna.exemplo/", meta_app_id="123",
                    meta_app_secret="segredo-app", meta_login_config_id="cfg9")  # fmt: skip


class WhatsAppFalso:
    def __init__(self):
        self.enviadas = []

    async def enviar_texto(self, para, texto, phone_number_id=None):
        self.enviadas.append((para, texto))
        return [f"wamid.out{len(self.enviadas)}"]


class MetaComColeta(FakeMeta):
    """Lista contas e responde à coleta com um dia de gasto por conta."""

    async def estrutura(self, conta_id):
        T = base.TipoObjeto
        return base.EstruturaConta(objetos=[
            base.ObjetoAnuncioDados(T.CAMPANHA, f"c{conta_id}", None, "Campanha", "active"),
            base.ObjetoAnuncioDados(T.CONJUNTO, f"s{conta_id}", f"c{conta_id}", "Conj", "active"),
            base.ObjetoAnuncioDados(T.ANUNCIO, f"a{conta_id}", f"s{conta_id}", "Ad", "active"),
        ], criativos=[])  # fmt: skip

    async def metricas_diarias(self, conta_id, inicio, fim):
        return [base.MetricaDiaria(f"a{conta_id}", fim, Decimal(int(conta_id) * 100), 1000, 800,
                                   10, 5, Decimal(0), Decimal(0), {"acoes": {}})]  # fmt: skip

    async def quebras(self, *a):
        return []

    async def relevancia_anuncios(self, *a):
        return []

    async def sinais_rastreamento(self, *a):
        return []

    async def historico_alteracoes(self, *a):
        return []


@pytest.fixture
async def novo(session):
    usuario, _ = await onboarding.criar_espaco(session, "5527911112222", "Bruno Lima")
    return usuario


@pytest.fixture
def cifrador():
    return CifradorLocal(os.urandom(32))


@pytest.fixture
def rotas_falsas(session, cifrador, monkeypatch):
    ativas = [replace(conta(n), situacao="ativa") for n in (1, 2)]
    wa, meta = WhatsAppFalso(), MetaComColeta(contas=ativas)

    async def _sessao():
        yield session

    trocas = []

    async def trocar(s, codigo, http=None):
        trocas.append(codigo)
        if codigo == "ruim":
            raise ErroMeta("código inválido", codigo=100)
        return "EAAtoken-longo"

    monkeypatch.setattr(rotas, "trocar_codigo", trocar)
    app.dependency_overrides.update({
        get_settings: lambda: SETTINGS, get_session: _sessao, get_cifrador: lambda: cifrador,
        get_fabrica_meta: lambda: meta, get_whatsapp: lambda: wa,
        get_sessionmaker: lambda: _SessaoCompartilhada(session),
    })  # fmt: skip
    yield wa, meta, trocas
    app.dependency_overrides.clear()


async def get(caminho):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        return await c.get(caminho, follow_redirects=False)


async def test_numero_novo_recebe_apresentacao_e_botao(session, novo):
    saida = await onboarding.pedir_conexao(session, novo, AGORA, SETTINGS)
    assert novo.papel.value == "admin" and novo.nome == "Bruno Lima"
    assert saida.textos[0].startswith("Oi, Bruno!") and "nada muda" in saida.textos[0]
    rotulo, _url = saida.link
    assert rotulo == "Conectar Facebook"
    # sem endereço público configurado não há link
    sem = await onboarding.criar_link(session, novo, AGORA, Settings(_env_file=None))
    assert sem is None


async def test_link_e_de_uso_unico_e_vence_em_15_minutos(session, novo):
    url = await onboarding.criar_link(session, novo, AGORA, SETTINGS)
    assert url.startswith("https://luna.exemplo/conexao/meta/iniciar?t=")
    segredo = parse_qs(urlparse(url).query)["t"][0]
    guardado = await session.scalar(select(LinkConexao))
    assert segredo not in guardado.segredo_hash  # só o hash fica no banco
    tarde = AGORA + timedelta(minutes=16)
    assert await onboarding.consumir_link(session, segredo, tarde) is None  # venceu
    assert (await onboarding.consumir_link(session, segredo, AGORA)).id == novo.id
    assert await onboarding.consumir_link(session, segredo, AGORA) is None  # já usado


def test_endereco_do_login_usa_a_configuracao_para_empresas():
    url = urlparse(oauth.url_login(SETTINGS, "abc"))
    q = parse_qs(url.query)
    assert url.netloc == "www.facebook.com" and url.path.endswith("/dialog/oauth")
    assert q["config_id"] == ["cfg9"] and q["state"] == ["abc"] and "scope" not in q
    assert q["redirect_uri"] == ["https://luna.exemplo/conexao/meta/retorno"]
    classico = parse_qs(urlparse(oauth.url_login(
        SETTINGS.model_copy(update={"meta_login_config_id": ""}), "abc")).query)  # fmt: skip
    assert classico["scope"] == [oauth.ESCOPOS]


async def test_troca_do_codigo_pede_token_longo():
    chamadas = []

    def responder(req: httpx.Request):
        p = dict(req.url.params)
        chamadas.append(p)
        if "code" in p:
            return httpx.Response(200, json={"access_token": "curto"})
        return httpx.Response(200, json={"access_token": "longo", "expires_in": 5184000})

    http = httpx.AsyncClient(transport=httpx.MockTransport(responder))
    assert await oauth.trocar_codigo(SETTINGS, "cod1", http) == "longo"
    assert chamadas[0]["code"] == "cod1" and chamadas[1]["fb_exchange_token"] == "curto"
    assert chamadas[1]["grant_type"] == "fb_exchange_token"

    erro = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(400, json={"error": {"message": "code expirado", "code": 100}})
        )
    )
    with pytest.raises(ErroMeta, match="code expirado"):
        await oauth.trocar_codigo(SETTINGS, "cod1", erro)


async def test_conexao_completa_do_botao_ao_resumo(session, novo, rotas_falsas):
    wa, meta, trocas = rotas_falsas
    url = await onboarding.criar_link(session, novo, datetime.now(UTC), SETTINGS)
    segredo = parse_qs(urlparse(url).query)["t"][0]

    r = await get(f"/conexao/meta/iniciar?t={segredo}")
    assert r.status_code == 302 and "facebook.com" in r.headers["location"]

    r = await get(f"/conexao/meta/retorno?code=cod1&state={segredo}")
    assert r.status_code == 200 and "Pode voltar ao WhatsApp" in r.text
    assert trocas == ["cod1"] and meta.tokens == ["EAAtoken-longo"] * len(meta.tokens)
    c = await session.scalar(select(Conexao).where(Conexao.usuario_id == novo.id))
    assert c.status == StatusConexao.ATIVA and "EAAtoken" not in c.token_criptografado
    assert len(await contas_visiveis(session, novo)) == 2
    textos = [t for _, t in wa.enviadas]
    assert textos[0].startswith("Conectado! Seu Facebook enxerga 2 conta(s)")
    assert "R$ 300,00 no total" in textos[-2] and "Conta 2: R$ 200,00" in textos[-2]
    assert "atualiza minhas contas" in textos[-1]
    assert all(para == "5527911112222" for para, _ in wa.enviadas)

    # o mesmo link não conecta de novo
    assert (await get(f"/conexao/meta/iniciar?t={segredo}")).status_code == 410
    assert (await get(f"/conexao/meta/retorno?code=cod2&state={segredo}")).status_code == 410
    assert trocas == ["cod1"]


async def test_cancelar_no_facebook_nao_gasta_o_link(session, novo, rotas_falsas):
    _, _, trocas = rotas_falsas
    url = await onboarding.criar_link(session, novo, datetime.now(UTC), SETTINGS)
    segredo = parse_qs(urlparse(url).query)["t"][0]
    r = await get(f"/conexao/meta/retorno?error=access_denied&state={segredo}")
    assert "cancelada" in r.text and trocas == []
    assert await onboarding.link_valido(session, segredo, datetime.now(UTC)) is not None


async def test_codigo_recusado_nao_grava_conexao(session, novo, rotas_falsas):
    url = await onboarding.criar_link(session, novo, datetime.now(UTC), SETTINGS)
    segredo = parse_qs(urlparse(url).query)["t"][0]
    r = await get(f"/conexao/meta/retorno?code=ruim&state={segredo}")
    assert r.status_code == 400
    assert await session.scalar(select(Conexao).where(Conexao.usuario_id == novo.id)) is None


async def test_conexao_vencida_pede_para_conectar_de_novo(session, novo):
    session.add(Conexao(organizacao_id=novo.organizacao_id, usuario_id=novo.id,
                        plataforma=onboarding.Plataforma.META, token_criptografado="x",
                        status=StatusConexao.EXPIRADA))  # fmt: skip
    await session.flush()
    saida = await onboarding.pedir_conexao(session, novo, AGORA, SETTINGS)
    assert "venceu" in saida.textos[0] and len(saida.textos) == 1 and saida.link
    # sem endereço público: avisa, sem botão e sem perder a explicação
    sem = await onboarding.pedir_conexao(session, novo, AGORA, Settings(_env_file=None))
    assert sem.link is None and "venceu" in sem.textos[0] and "disponível" in sem.textos[-1]


class LLMSemConexao:
    def __init__(self, resposta: str | None = None):
        self.resposta, self.chamadas = resposta, []

    async def gerar(self, mensagens, *, system=None, max_tokens=16000):
        self.chamadas.append((mensagens, system))
        if self.resposta is None:
            raise RuntimeError("fora do ar")
        from agente_trafego.llm.base import RespostaLLM

        return RespostaLLM(self.resposta, "teste", 1, 1)


async def _ja_apresentado(session, usuario):
    from agente_trafego.db.models import DirecaoMensagem, MensagemWhatsApp

    session.add(
        MensagemWhatsApp(
            organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
            wa_message_id=f"saida-{usuario.id}", direcao=DirecaoMensagem.SAIDA,
            tipo="text", conteudo="Oi, Bruno! Sou o copiloto de tráfego da Luna.",
        )
    )  # fmt: skip
    await session.flush()


async def test_depois_da_apresentacao_responde_ao_que_foi_dito(session, novo):
    await _ja_apresentado(session, novo)
    llm = LLMSemConexao("Claro, o botão novo está aqui embaixo — vale 15 minutos.")
    saida = await onboarding.pedir_conexao(
        session, novo, AGORA, SETTINGS, texto="me manda o botao dnv", llm=llm
    )
    assert saida.textos == ["Claro, o botão novo está aqui embaixo, vale 15 minutos."]
    assert saida.link[0] == "Conectar Facebook"
    mensagens, sistema = llm.chamadas[0]
    assert "me manda o botao dnv" in mensagens[0]["content"] and "Não repita" in sistema


async def test_sem_llm_manda_link_novo_sem_repetir_apresentacao(session, novo):
    await _ja_apresentado(session, novo)
    saida = await onboarding.pedir_conexao(
        session, novo, AGORA, SETTINGS, texto="oi", llm=LLMSemConexao(None)
    )
    assert len(saida.textos) == 1 and not saida.textos[0].startswith("Oi")
    assert saida.link is not None


@pytest.mark.parametrize(
    "texto",
    ["pode me mandar o botão de novo pra reconectar", "quero conectar outro facebook",
     "me manda o link de conexão", "como faço pra trocar o login do face?"],
)  # fmt: skip
def test_reconhece_pedido_de_reconexao(texto):
    from agente_trafego.grafos.entrada.grafo import pede_reconexao

    assert pede_reconexao(texto)


@pytest.mark.parametrize("texto", ["como tá a conta?", "qual campanha converte mais?"])
def test_pergunta_comum_nao_e_reconexao(texto):
    from agente_trafego.grafos.entrada.grafo import pede_reconexao

    assert not pede_reconexao(texto)


async def test_reconexao_manda_botao_novo(session, novo):
    saida = await onboarding.oferecer_reconexao(session, novo, AGORA, SETTINGS)
    assert "conectar de novo" in saida.textos[0] and saida.link[0] == "Conectar Facebook"


@pytest.mark.parametrize(
    "texto",
    ["atualiza minhas contas", "chegou conta nova pra mim", "tenho uma conta nova",
     "atualizar os acessos"],
)  # fmt: skip
def test_reconhece_pedido_de_atualizar_contas(texto):
    from agente_trafego.grafos.entrada.grafo import pede_atualizar_contas

    assert pede_atualizar_contas(texto)


async def test_atualizar_contas_traz_conta_nova_sem_reconectar(session, novo):
    from agente_trafego.atualizar_contas import atualizar_contas
    from agente_trafego.integracoes.meta.conexao import conectar_meta

    cifrador = CifradorLocal(os.urandom(32))
    meta = FakeMeta([conta(1)])
    await conectar_meta(session, usuario=novo, token="EAAx", cifrador=cifrador, fabrica_meta=meta)
    meta.contas = [conta(1), replace(conta(2), situacao="ativa")]
    saida = await atualizar_contas(session, novo, AGORA, cifrador=cifrador, fabrica=meta)
    assert "2 conta(s), 1 nova(s): Conta 2" in saida.textos[0]
    assert len(await contas_visiveis(session, novo)) == 2


async def test_atualizar_sem_novidade_explica_e_manda_botao(session, novo, monkeypatch):
    from agente_trafego.atualizar_contas import atualizar_contas
    from agente_trafego.integracoes.meta.conexao import conectar_meta

    monkeypatch.setattr(onboarding, "get_settings", lambda: SETTINGS)
    cifrador = CifradorLocal(os.urandom(32))
    meta = FakeMeta([conta(1)])
    await conectar_meta(session, usuario=novo, token="EAAx", cifrador=cifrador, fabrica_meta=meta)
    saida = await atualizar_contas(session, novo, AGORA, cifrador=cifrador, fabrica=meta)
    assert "não apareceu conta nova" in saida.textos[0] and saida.link is not None


async def test_boas_vindas_interrompidas_sao_retomadas_sem_repetir(session, novo, cifrador):
    from agente_trafego.canais.conexao import boas_vindas, retomar_boas_vindas
    from agente_trafego.integracoes.meta.conexao import conectar_meta

    meta = MetaComColeta(contas=[replace(conta(1), situacao="ativa")])
    await conectar_meta(session, usuario=novo, token="EAAx", cifrador=cifrador, fabrica_meta=meta)
    await session.flush()
    conexao = await session.scalar(select(Conexao).where(Conexao.usuario_id == novo.id))
    conexao.boas_vindas_iniciada_em = datetime.now(UTC)  # login pelo botão
    await session.flush()
    assert conexao.boas_vindas_em is None  # servidor caiu antes de terminar

    wa = WhatsAppFalso()
    await retomar_boas_vindas(espera=0, sessionmaker=_SessaoCompartilhada(session), whatsapp=wa,
                              cifrador=cifrador, fabrica=meta)  # fmt: skip
    textos = [t for _, t in wa.enviadas]
    assert textos[0].startswith("Pronto.")  # só o resumo que faltava, sem aviso de volta
    assert not any(t.startswith(("Conectado", "Voltei")) for t in textos)
    assert any("R$ 100,00 no total" in t for t in textos)
    await session.refresh(conexao)
    assert conexao.boas_vindas_em is not None

    wa2 = WhatsAppFalso()  # já entregue: um novo reinício não manda de novo
    await retomar_boas_vindas(espera=0, sessionmaker=_SessaoCompartilhada(session), whatsapp=wa2,
                              cifrador=cifrador, fabrica=meta)  # fmt: skip
    assert wa2.enviadas == []

    # a atualização diária de acessos refaz a conexão: não pode reabrir as boas-vindas
    await conectar_meta(session, usuario=novo, token="EAAx", cifrador=cifrador, fabrica_meta=meta)
    await session.flush()
    wa3 = WhatsAppFalso()
    await retomar_boas_vindas(espera=0, sessionmaker=_SessaoCompartilhada(session), whatsapp=wa3,
                              cifrador=cifrador, fabrica=meta)  # fmt: skip
    assert wa3.enviadas == []
    assert boas_vindas  # usado pela rota de retorno


async def test_reconexao_so_confirma_e_nunca_repete_o_resumo(session, novo, rotas_falsas):
    wa, _, _ = rotas_falsas
    for codigo in ("cod1", "cod2"):  # a primeira conexão e, depois, uma reconexão pelo botão
        url = await onboarding.criar_link(session, novo, datetime.now(UTC), SETTINGS)
        segredo = parse_qs(urlparse(url).query)["t"][0]
        r = await get(f"/conexao/meta/retorno?code={codigo}&state={segredo}")
        assert r.status_code == 200
    textos = [t for _, t in wa.enviadas]
    assert sum(t.startswith("Pronto.") for t in textos) == 1  # o resumo veio uma vez só
    assert textos[-1].startswith("Conectado de novo. Seu Facebook segue enxergando 2 conta(s)")
    assert "seguir de onde parou" in r.text


async def test_resumo_nao_interrompe_quem_ja_esta_conversando(session, novo, cifrador):
    from agente_trafego.canais.conexao import boas_vindas
    from agente_trafego.db.models import DirecaoMensagem, MensagemWhatsApp
    from agente_trafego.integracoes.meta.conexao import conectar_meta

    meta = MetaComColeta(contas=[replace(conta(1), situacao="ativa")])
    await conectar_meta(session, usuario=novo, token="EAAx", cifrador=cifrador, fabrica_meta=meta)
    conexao = await session.scalar(select(Conexao).where(Conexao.usuario_id == novo.id))
    conexao.boas_vindas_iniciada_em = datetime.now(UTC) - timedelta(minutes=3)
    session.add(MensagemWhatsApp(organizacao_id=novo.organizacao_id, usuario_id=novo.id,
                                 wa_message_id="wamid.x", direcao=DirecaoMensagem.ENTRADA,
                                 tipo="text", conteudo="como está a conta 1?",
                                 criado_em=datetime.now(UTC) - timedelta(minutes=1)))  # fmt: skip
    await session.flush()

    wa = WhatsAppFalso()
    await boas_vindas(usuario_id=novo.id, organizacao_id=novo.organizacao_id, whatsapp=wa,
                      sessionmaker=_SessaoCompartilhada(session), cifrador=cifrador,
                      fabrica=meta)  # fmt: skip
    textos = [t for _, t in wa.enviadas]
    assert textos[0].startswith("Conectado!")
    assert not any(t.startswith("Pronto.") or "atualiza minhas contas" in t for t in textos)
    await session.refresh(conexao)
    assert conexao.boas_vindas_em is not None
