import hashlib
import hmac
import json

import pytest
from httpx import ASGITransport, AsyncClient
from llm_falso import FakeLLM
from sqlalchemy import select

from agente_trafego.canais.whatsapp.cliente import get_whatsapp
from agente_trafego.canais.whatsapp.resposta import MSG_ERRO, MSG_SO_TEXTO, MSG_SUSPENSO
from agente_trafego.config import Settings, get_settings
from agente_trafego.db.models import (
    Conexao,
    DirecaoMensagem,
    MensagemWhatsApp,
    Organizacao,
    Papel,
    Plataforma,
    StatusOrganizacao,
    StatusUsuario,
    Usuario,
)
from agente_trafego.db.session import get_session, get_sessionmaker
from agente_trafego.llm.fabrica import get_llm
from agente_trafego.main import app

SECRET = "app-secret-teste"
SETTINGS = Settings(
    _env_file=None, whatsapp_app_secret=SECRET, whatsapp_verify_token="verifica-123"
)


class FakeWhatsApp:
    def __init__(self):
        self.enviadas, self.botoes = [], []

    async def enviar_texto(self, para, texto, phone_number_id=None):
        self.enviadas.append((para, texto, phone_number_id))
        return [f"wamid.out{len(self.enviadas)}"]

    async def enviar_botoes(self, para, texto, botoes, phone_number_id=None):
        self.enviadas.append((para, texto, phone_number_id))
        self.botoes.append(botoes)
        return [f"wamid.out{len(self.enviadas)}"]

    async def baixar_midia(self, midia_id):
        return b"audio", "audio/ogg"


class _SessaoCompartilhada:
    """Faz o sessionmaker da tarefa em segundo plano reutilizar a sessão do teste."""

    def __init__(self, session):
        self.session = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def fakes(session):
    llm, wa = FakeLLM(), FakeWhatsApp()

    async def _sessao():
        yield session

    app.dependency_overrides.update(
        {
            get_settings: lambda: SETTINGS,
            get_session: _sessao,
            get_llm: lambda: llm,
            get_whatsapp: lambda: wa,
            get_sessionmaker: lambda: _SessaoCompartilhada(session),
        }
    )
    yield llm, wa
    app.dependency_overrides.clear()


async def criar_usuario(session, org, nome, tel, papel=Papel.GESTOR):
    """Usuário com o Facebook já conectado (o onboarding tem testes próprios)."""
    u = Usuario(organizacao_id=org.id, nome=nome, telefone_whatsapp=tel, papel=papel)
    session.add(u)
    await session.flush()
    session.add(Conexao(organizacao_id=org.id, usuario_id=u.id, plataforma=Plataforma.META,
                        token_criptografado="x"))  # fmt: skip
    await session.flush()
    return u


@pytest.fixture
async def organizacao(session):
    o = Organizacao(nome="Agência Teste")
    session.add(o)
    await session.flush()
    return o


@pytest.fixture
async def gestor(session, organizacao):
    return await criar_usuario(session, organizacao, "Ana Gestora", "5511999998888")


def payload(de="5511999998888", msg_id="wamid.in1", tipo="text", texto="Como estão as campanhas?"):
    m = {"id": msg_id, "from": de, "timestamp": "1700000000", "type": tipo}
    m[tipo] = {"body": texto} if tipo == "text" else {"id": "media1"}
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "5511400000000",
                                "phone_number_id": "PN1",
                            },
                            "contacts": [{"profile": {"name": "Ana"}, "wa_id": de}],
                            "messages": [m],
                        },
                    }
                ],
            }
        ],
    }


async def post(dados, assinatura: str | None = "auto"):
    corpo = json.dumps(dados).encode()
    headers = {"Content-Type": "application/json"}
    if assinatura == "auto":
        assinatura = "sha256=" + hmac.new(SECRET.encode(), corpo, hashlib.sha256).hexdigest()
    if assinatura:
        headers["X-Hub-Signature-256"] = assinatura
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        return await c.post("/webhook/whatsapp", content=corpo, headers=headers)


async def mensagens(session, usuario):
    r = await session.scalars(
        select(MensagemWhatsApp)
        .where(MensagemWhatsApp.usuario_id == usuario.id)
        .order_by(MensagemWhatsApp.criado_em, MensagemWhatsApp.direcao)
    )
    return list(r)


# --- verificação (GET) ---


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"hub.mode": "subscribe", "hub.verify_token": "verifica-123", "hub.challenge": "42"}, 200),
        ({"hub.mode": "subscribe", "hub.verify_token": "errado", "hub.challenge": "42"}, 403),
        ({}, 403),
    ],
)
async def test_verificacao(fakes, params, status):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/webhook/whatsapp", params=params)
    assert r.status_code == status
    if status == 200:
        assert r.text == "42"


# --- recebimento (POST) ---


async def test_assinatura_invalida_e_recusada(fakes, gestor):
    llm, wa = fakes
    assert (await post(payload(), assinatura="sha256=00")).status_code == 403
    assert (await post(payload(), assinatura=None)).status_code == 403
    assert llm.chamadas == [] and wa.enviadas == []


async def test_usuario_identificado_pela_tabela_usuarios(fakes, gestor, organizacao, session):
    llm, wa = fakes
    r = await post(payload())
    assert r.status_code == 200
    assert len(llm.chamadas) == 1  # só a interpretação: conversa tem resposta fixa
    assert (
        "<mensagem>\nComo estão as campanhas?\n</mensagem>"
        in (llm.chamadas[0]["mensagens"][0]["content"])
    )
    assert len(wa.enviadas) == 1 and wa.enviadas[0][0] == "5511999998888"
    assert wa.enviadas[0][2] == "PN1"
    regs = await mensagens(session, gestor)
    assert [(m.direcao, m.conteudo) for m in regs] == [
        (DirecaoMensagem.ENTRADA, "Como estão as campanhas?"),
        (DirecaoMensagem.SAIDA, wa.enviadas[0][1]),
    ]
    assert {m.organizacao_id for m in regs} == {organizacao.id}


async def test_wa_id_sem_nono_digito_identifica_usuario(fakes, gestor):
    _, wa = fakes
    await post(payload(de="551199998888"))
    assert wa.enviadas[0][0] == "551199998888"  # responde no wa_id que a Meta mandou


async def test_reenvio_da_meta_nao_responde_duas_vezes(fakes, gestor):
    llm, wa = fakes
    await post(payload())
    await post(payload())
    assert len(llm.chamadas) == 1 and len(wa.enviadas) == 1


async def test_numero_novo_ganha_espaco_e_pedido_de_conexao(fakes, gestor, session):
    llm, wa = fakes
    r = await post(payload(de="5521988887777"))
    assert r.status_code == 200
    novo = await session.scalar(select(Usuario).where(Usuario.telefone_whatsapp == "5521988887777"))
    assert novo is not None and novo.papel == Papel.ADMIN and novo.nome == "Ana"
    assert novo.organizacao_id != gestor.organizacao_id  # espaço próprio
    assert llm.chamadas == [] and "Facebook" in wa.enviadas[-1][1]


async def test_numero_novo_ignorado_com_entrada_fechada(fakes, gestor):
    llm, wa = fakes
    app.dependency_overrides[get_settings] = lambda: SETTINGS.model_copy(
        update={"whatsapp_aceitar_novos": False}
    )
    r = await post(payload(de="5521988887777"))
    assert r.status_code == 200
    assert llm.chamadas == [] and wa.enviadas == []


async def test_audio_responde_que_so_entende_texto(fakes, gestor):
    llm, wa = fakes
    await post(payload(tipo="audio"))
    assert llm.chamadas == []
    assert wa.enviadas[0][1] == MSG_SO_TEXTO


async def test_organizacao_suspensa(fakes, gestor, organizacao, session):
    llm, wa = fakes
    organizacao.status = StatusOrganizacao.SUSPENSO
    await session.flush()
    await post(payload())
    assert llm.chamadas == []
    assert wa.enviadas[0][1] == MSG_SUSPENSO


async def test_usuario_inativo(fakes, gestor, session):
    llm, wa = fakes
    gestor.status = StatusUsuario.INATIVO
    await session.flush()
    await post(payload())
    assert llm.chamadas == []
    assert wa.enviadas[0][1] == MSG_SUSPENSO


async def test_falha_do_llm_vira_mensagem_amigavel(fakes, gestor):
    llm, wa = fakes
    llm.erro = RuntimeError("bedrock 403")
    assert (await post(payload())).status_code == 200
    assert wa.enviadas[0][1] == MSG_ERRO


async def test_dados_isolados_entre_organizacoes(fakes, gestor, session):
    outra = Organizacao(nome="Outra Agência")
    session.add(outra)
    await session.flush()
    bruno = await criar_usuario(session, outra, "Bruno", "5521977776666")
    await post(payload(de="5521977776666", msg_id="wamid.b1", texto="oi"))
    assert await mensagens(session, gestor) == []
    regs = await mensagens(session, bruno)
    assert len(regs) == 2 and {m.organizacao_id for m in regs} == {outra.id}


async def test_dois_usuarios_da_mesma_organizacao(fakes, gestor, organizacao, session):
    llm, _ = fakes
    caio = await criar_usuario(session, organizacao, "Caio Coordenador", "5531966665555")
    await post(payload(de="5531966665555", msg_id="wamid.c1", texto="oi"))
    assert len(llm.chamadas) == 1
    assert await mensagens(session, gestor) == []
    assert len(await mensagens(session, caio)) == 2


async def test_token_colado_nao_e_gravado_nem_vai_ao_llm(fakes, gestor, session):
    llm, wa = fakes
    token = "EAA" + "x1" * 40
    await post(payload(texto=f"meu token é {token}"))
    assert llm.chamadas == []
    assert "token ou uma chave" in wa.enviadas[0][1]
    regs = await mensagens(session, gestor)
    assert regs[0].conteudo is None  # a mensagem existe, o conteúdo não


async def test_resposta_de_botao_chega_como_texto(fakes, gestor):
    llm, _ = fakes
    dados = payload(tipo="text")
    m = dados["entry"][0]["changes"][0]["value"]["messages"][0]
    m["type"] = "interactive"
    m["interactive"] = {"type": "button_reply", "button_reply": {"id": "ajuda", "title": "Ajuda"}}
    del m["text"]
    await post(dados)
    assert "<mensagem>\najuda\n</mensagem>" in llm.chamadas[0]["mensagens"][0]["content"]


class FakeTranscritor:
    disponivel = True

    async def transcrever(self, audio, mime):
        return "como estão as campanhas?"


async def test_audio_transcrito_segue_como_texto(fakes, gestor, session):
    from agente_trafego.canais.whatsapp.transcricao import get_transcritor

    llm, _ = fakes
    app.dependency_overrides[get_transcritor] = FakeTranscritor
    await post(payload(tipo="audio"))
    assert (
        "<mensagem>\ncomo estão as campanhas?\n</mensagem>"
        in (llm.chamadas[0]["mensagens"][0]["content"])
    )
    regs = await mensagens(session, gestor)
    assert regs[0].conteudo == "como estão as campanhas?"  # o histórico guarda o entendido


async def test_resposta_em_varias_mensagens_sai_uma_por_vez_com_pausa(monkeypatch):
    from agente_trafego.canais.whatsapp import resposta
    from agente_trafego.canais.whatsapp.payload import MensagemRecebida
    from agente_trafego.grafos.comando.estado import Saida

    pausas = []

    async def dormir(s):
        pausas.append(s)

    monkeypatch.setattr(resposta.asyncio, "sleep", dormir)
    wa = FakeWhatsApp()
    wa.intervalo = 2.0

    class SessaoMuda:
        async def execute(self, *a, **k):
            class R:
                rowcount = 1

            return R()

    async def registrar(*a, **k):
        return True

    monkeypatch.setattr(resposta, "registrar_mensagem", registrar)
    msg = MensagemRecebida(de="5511999998888", wa_message_id="wamid.in", tipo="text",
                           texto="oi", phone_number_id="pn1")  # fmt: skip
    await resposta._enviar(SessaoMuda(), msg, None, None, Saida(["um", "dois", "três"]), wa)
    assert [t for _, t, _ in wa.enviadas] == ["um", "dois", "três"]
    assert pausas == [2.0, 2.0]  # pausa entre as mensagens, não antes da primeira
    assert resposta.tempo_digitando("x" * 200, 3.0) == 5.0
    assert resposta.tempo_digitando("curta", 3.0) == 3.0
    assert resposta.tempo_digitando("x" * 2000, 3.0) == 7.0


async def test_marca_como_lida_e_digitando(monkeypatch):
    import httpx

    from agente_trafego.canais.whatsapp.cliente import WhatsAppCloudAPI

    corpos = []

    def handler(req):
        corpos.append(req.content)
        return httpx.Response(200, json={"success": True})

    api = WhatsAppCloudAPI(SETTINGS, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await api.lida_e_digitando("wamid.in", "pn1")
    assert b'"status":"read"' in corpos[0].replace(b" ", b"") and b"typing_indicator" in corpos[0]


async def test_mensagens_seguidas_viram_uma_resposta_so(session, organizacao, gestor):
    from agente_trafego.canais.whatsapp.payload import MensagemRecebida
    from agente_trafego.canais.whatsapp.resposta import _rajada
    from agente_trafego.db.models import DirecaoMensagem
    from agente_trafego.db.repositorios import registrar_mensagem

    async def entra(wid, texto):
        await registrar_mensagem(session, organizacao_id=organizacao.id, usuario_id=gestor.id,
                                 wa_message_id=wid, direcao=DirecaoMensagem.ENTRADA,
                                 tipo="text", conteudo=texto)  # fmt: skip
        return MensagemRecebida(de="x", wa_message_id=wid, tipo="text", texto=texto,
                                phone_number_id="pn")  # fmt: skip

    await registrar_mensagem(session, organizacao_id=organizacao.id, usuario_id=gestor.id,
                             wa_message_id="out0", direcao=DirecaoMensagem.SAIDA, tipo="text",
                             conteudo="Tudo bem, e aí!")  # fmt: skip
    m1 = await entra("in1", "como tá a conta essa semana?")
    await entra("in2", "tenho reunião com ele")
    m3 = await entra("in3", "amanhã")
    assert await _rajada(session, m1, gestor.id) is None  # outra tarefa responde
    assert await _rajada(session, m3, gestor.id) == (
        "como tá a conta essa semana?\n\ntenho reunião com ele\n\namanhã"
    )


async def test_resposta_antiga_e_descartada_se_chegou_mensagem_nova(session, organizacao, gestor):
    from agente_trafego.canais.whatsapp.payload import MensagemRecebida
    from agente_trafego.canais.whatsapp.resposta import _ainda_e_a_ultima
    from agente_trafego.db.models import DirecaoMensagem
    from agente_trafego.db.repositorios import registrar_mensagem

    for wid in ("a1", "a2"):
        await registrar_mensagem(session, organizacao_id=organizacao.id, usuario_id=gestor.id,
                                 wa_message_id=wid, direcao=DirecaoMensagem.ENTRADA,
                                 tipo="text", conteudo=wid)  # fmt: skip
    m = lambda w: MensagemRecebida(de="x", wa_message_id=w, tipo="text", texto=w,
                                   phone_number_id="pn")  # fmt: skip
    assert not await _ainda_e_a_ultima(session, m("a1"), gestor.id)
    assert await _ainda_e_a_ultima(session, m("a2"), gestor.id)
