from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from agente_trafego import onboarding
from agente_trafego.config import Settings
from agente_trafego.db.models import (
    Conexao,
    DirecaoMensagem,
    MensagemWhatsApp,
    Plataforma,
    StatusConexao,
)
from agente_trafego.rotina.avisos import avisar_vencimentos, limiar_atual, quando

AGORA = datetime(2026, 12, 20, 6, tzinfo=UTC)
SETTINGS = Settings(_env_file=None, app_url_publica="https://luna.exemplo")


class WhatsAppAvisos:
    def __init__(self):
        self.links, self.modelos = [], []

    async def enviar_link(self, para, texto, rotulo, url, phone_number_id=None):
        self.links.append((para, texto, url))
        return [f"wamid.l{len(self.links)}"]

    async def enviar_modelo(self, para, nome, corpo, botao_url=None, idioma="pt_BR",
                            phone_number_id=None):  # fmt: skip
        self.modelos.append((para, nome, corpo, botao_url))
        return [f"wamid.m{len(self.modelos)}"]


@pytest.fixture
async def conectado(session):
    usuario, _ = await onboarding.criar_espaco(session, "5527933334444", "Ana Souza")
    conexao = Conexao(organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
                      plataforma=Plataforma.META, token_criptografado="x",
                      status=StatusConexao.ATIVA)  # fmt: skip
    session.add(conexao)
    await session.flush()
    return usuario, conexao


async def _avisar(session, wa, agora=AGORA):
    return await avisar_vencimentos(session, wa, agora, SETTINGS)


def test_limiares():
    assert limiar_atual(timedelta(days=10)) is None
    assert limiar_atual(timedelta(days=6)) == 7
    assert limiar_atual(timedelta(hours=20)) == 1
    assert quando(timedelta(days=6, hours=3)) == "6 dias"
    assert quando(timedelta(hours=5)) == "menos de 1 dia"


async def test_fora_da_janela_usa_modelo_e_nao_repete(session, conectado):
    usuario, conexao = conectado
    conexao.expira_em = AGORA + timedelta(days=6)
    wa = WhatsAppAvisos()
    r = await _avisar(session, wa)
    assert r.avisados == [str(usuario.id)] and wa.links == []
    _, nome, corpo, segredo = wa.modelos[0]
    assert nome == "acesso_facebook_vencendo" and corpo == ["Ana", "6 dias"] and len(segredo) > 20
    # no dia seguinte, ainda no limiar de 7 dias: não repete
    await _avisar(session, wa, AGORA + timedelta(days=1))
    assert len(wa.modelos) == 1
    # a 1 dia do vencimento: avisa de novo
    await _avisar(session, wa, AGORA + timedelta(days=5, hours=12))
    assert len(wa.modelos) == 2 and wa.modelos[1][2] == ["Ana", "menos de 1 dia"]


async def test_dentro_da_janela_manda_texto_com_botao(session, conectado):
    usuario, conexao = conectado
    agora = datetime.now(UTC)
    conexao.expira_em = agora + timedelta(days=3)
    session.add(MensagemWhatsApp(organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
                                 wa_message_id="in1", direcao=DirecaoMensagem.ENTRADA,
                                 tipo="text", conteudo="oi"))  # fmt: skip
    await session.flush()
    wa = WhatsAppAvisos()
    await _avisar(session, wa, agora)
    assert wa.modelos == [] and "vence em" in wa.links[0][1]
    assert wa.links[0][2].startswith("https://luna.exemplo/conexao/meta/iniciar?t=")


async def test_longe_do_vencimento_nao_avisa_e_vencida_expira(session, conectado):
    _, conexao = conectado
    conexao.expira_em = AGORA + timedelta(days=40)
    wa = WhatsAppAvisos()
    r = await _avisar(session, wa)
    assert r.avisados == [] and wa.modelos == wa.links == []
    conexao.expira_em = AGORA - timedelta(hours=1)
    r = await _avisar(session, wa)
    assert r.vencidos and conexao.status == StatusConexao.EXPIRADA
    assert (await session.scalar(select(Conexao.status))) is not None
