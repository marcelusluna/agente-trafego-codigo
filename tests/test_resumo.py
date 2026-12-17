# ruff: noqa: F811
"""Resumo da manhã: envio dentro e fora da janela do WhatsApp, adiamento, botões e
preferência de horário. Banco de verdade; detecção controlada; Meta e WhatsApp falsos."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from llm_falso import FakeLLM
from sqlalchemy import select
from test_criativo import MetaEscrita, ag, cifrador, pronto  # noqa: F401

from agente_trafego.db.models import DirecaoMensagem, MensagemWhatsApp, ResumoDiario
from agente_trafego.escrita import ajustes
from agente_trafego.grafos.entrada.grafo import Contexto, processar
from agente_trafego.resumo import envio
from agente_trafego.resumo.deteccao import Item

AGORA = datetime(2026, 12, 10, 11, 10, tzinfo=UTC)  # 8h10 em Brasília


class WhatsAppResumo:
    def __init__(self):
        self.enviadas = []

    async def enviar_texto(self, para, texto, phone_number_id=None):
        self.enviadas.append(("texto", texto, []))
        return [f"w{len(self.enviadas)}"]

    async def enviar_botoes(self, para, texto, botoes, phone_number_id=None):
        self.enviadas.append(("botoes", texto, botoes))
        return [f"w{len(self.enviadas)}"]

    async def enviar_modelo(self, para, nome, corpo, botao_url=None, botao_resposta=None,
                            idioma="pt_BR", phone_number_id=None):  # fmt: skip
        self.enviadas.append(("modelo", nome, corpo, botao_resposta))
        return [f"w{len(self.enviadas)}"]


def _itens(ag):
    return [
        Item("custo_alto:a1", "custo_alto", str(ag.conta.id), "Cliente X",
             "*Cliente X*: custo dobrou. Pausar ele?", Decimal(40),
             {"acao": "pausar", "objeto": {"id": "a1", "nome": "01 - Ad 16 - BLACK 04",
                                           "tipo": "anuncio"}}, ["a1"]),
        Item("pixel:k", "pixel", str(ag.conta.id), "Cliente X", "*Cliente X*: pixel caiu.",
             Decimal(10)),
    ]  # fmt: skip


@pytest.fixture(autouse=True)
async def com_telefone(session, ag):
    ag.gestor.telefone_whatsapp = "5527911112222"
    await session.flush()


@pytest.fixture(autouse=True)
def sem_relatorio(monkeypatch):
    """O relatório diário tem os próprios testes (test_relatorio.py)."""

    async def nenhum(*_a, **_k):
        return []

    monkeypatch.setattr(envio.relatorio, "do_dia", nenhum)


@pytest.fixture
def detectado(monkeypatch, ag):
    async def montar(session, usuario, agora):
        return _itens(ag), 3, None

    monkeypatch.setattr(envio, "montar", montar)


async def _entrada(session, usuario, quando):
    session.add(MensagemWhatsApp(organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
                                 wa_message_id=f"in{quando.timestamp()}",
                                 direcao=DirecaoMensagem.ENTRADA, tipo="text", conteudo="oi",
                                 criado_em=quando))  # fmt: skip
    await session.flush()


async def test_dentro_da_janela_manda_um_item_por_mensagem(session, pronto, detectado):
    ag, _ = pronto
    await _entrada(session, ag.gestor, AGORA - timedelta(hours=5))
    wa = WhatsAppResumo()
    r = await envio.enviar_resumos(session, wa, AGORA)
    assert r.enviados == [str(ag.gestor.id)]
    assert len(wa.enviadas) == 2
    assert (
        wa.enviadas[0][1].startswith("Bom dia, ") and "2 pontos pedem atenção" in wa.enviadas[0][1]
    )
    assert [t for _, t in wa.enviadas[0][2]] == ["Pausar", "Vou resolver", "Outra opção"]
    # uma vez por dia
    await envio.enviar_resumos(session, wa, AGORA + timedelta(hours=1))
    assert len(wa.enviadas) == 2


async def test_fora_da_janela_vai_modelo_e_ver_entrega(session, pronto, detectado, cifrador):
    ag, fake = pronto
    wa = WhatsAppResumo()
    r = await envio.enviar_resumos(session, wa, AGORA)
    assert r.modelos == [str(ag.gestor.id)]
    assert wa.enviadas == [("modelo", "resumo_do_dia",
                            [ag.gestor.nome.split()[0], "2 pontos pedem atenção nas suas contas"],
                            "resumo:ver")]  # fmt: skip
    ctx = Contexto(llm=FakeLLM(), cifrador=cifrador, fabrica=fake, escrita_ativa=True)
    saida = await processar(session, ag.gestor, "resumo:ver", agora=AGORA + timedelta(minutes=5),
                            ctx=ctx)  # fmt: skip
    assert len(saida.textos) == 2 and "custo dobrou" in saida.textos[0]
    assert [b.id for b in saida.botoes_por_texto[0]] == ["resumo:pausar:0", "resumo:visto:0",
                                                         "resumo:outra:0"]  # fmt: skip


async def test_conversa_em_andamento_adia(session, pronto, detectado):
    ag, _ = pronto
    await _entrada(session, ag.gestor, AGORA - timedelta(minutes=5))
    wa = WhatsAppResumo()
    r = await envio.enviar_resumos(session, wa, AGORA)
    assert r.adiados == [str(ag.gestor.id)] and wa.enviadas == []
    r = await envio.enviar_resumos(session, wa, AGORA + timedelta(hours=1))
    assert r.enviados == [str(ag.gestor.id)] and len(wa.enviadas) == 2


async def test_fora_da_hora_nao_manda(session, pronto, detectado):
    wa = WhatsAppResumo()
    await envio.enviar_resumos(session, wa, AGORA - timedelta(hours=2))  # 6h10
    await envio.enviar_resumos(session, wa, AGORA + timedelta(hours=5))  # 13h10
    assert wa.enviadas == []


async def test_dia_tranquilo_fora_da_janela_nao_puxa_conversa(session, pronto, monkeypatch):
    async def montar(session, usuario, agora):
        return [], 3, None

    monkeypatch.setattr(envio, "montar", montar)
    wa = WhatsAppResumo()
    await envio.enviar_resumos(session, wa, AGORA)
    assert wa.enviadas == []


async def test_ja_estou_vendo_nao_repete_e_pausar_vira_proposta(
    session, pronto, detectado, cifrador
):
    ag, fake = pronto
    await _entrada(session, ag.gestor, AGORA - timedelta(hours=5))
    await envio.enviar_resumos(session, WhatsAppResumo(), AGORA)
    ctx = Contexto(llm=FakeLLM(), cifrador=cifrador, fabrica=fake, escrita_ativa=True)
    visto = await processar(session, ag.gestor, "resumo:visto:1", agora=AGORA, ctx=ctx)
    assert visto.textos[0].startswith("Combinado. No dia 12/12 eu confiro se os eventos do pixel")
    linha = await session.scalar(select(ResumoDiario))
    assert linha.vistos == ["pixel:k"]
    assert await envio._vistos(session, ag.gestor, envio.dia_local(AGORA)) == {"pixel:k"}

    proposta = await processar(session, ag.gestor, "resumo:pausar:0", agora=AGORA, ctx=ctx)
    assert 'Pausar o anúncio "01 - Ad 16 - BLACK 04"' in proposta.textos[0]
    assert [b.id for b in proposta.botoes] == [ajustes.CONFIRMAR, ajustes.CANCELAR]


async def test_preferencia_de_horario_pelo_whatsapp(session, pronto, cifrador):
    ag, fake = pronto
    ctx = Contexto(llm=FakeLLM(), cifrador=cifrador, fabrica=fake)
    s = await processar(session, ag.gestor, "manda o resumo às 7h", agora=AGORA, ctx=ctx)
    assert "às 7h" in s.textos[0] and ag.gestor.resumo_hora == 7
    s = await processar(session, ag.gestor, "manda o resumo às 15h", agora=AGORA, ctx=ctx)
    assert "entre 7h e 12h" in s.textos[0] and ag.gestor.resumo_hora == 7
    await processar(session, ag.gestor, "desliga o resumo", agora=AGORA, ctx=ctx)
    assert ag.gestor.resumo_ativo is False
    await processar(session, ag.gestor, "liga o resumo de novo", agora=AGORA, ctx=ctx)
    assert ag.gestor.resumo_ativo is True


async def test_montar_com_dados_reais_do_banco(session, pronto):
    ag, _ = pronto
    itens, n, resultado = await envio.montar(session, ag.gestor, AGORA)
    assert n == 1 and resultado is None and len(itens) <= 3


async def test_aviso_de_ritmo_do_mes_nao_repete_na_semana(session, ag):
    hoje = AGORA.date()
    ritmo = {"chave": f"verba_estoura:{ag.conta.id}:2026-12", "tipo": "verba_estoura"}
    outro = {"chave": "pixel:k", "tipo": "pixel"}
    for dias_atras in (3, 9):
        session.add(ResumoDiario(organizacao_id=ag.gestor.organizacao_id, usuario_id=ag.gestor.id,
                                 data=hoje - timedelta(days=dias_atras), status="enviado",
                                 itens=[{**ritmo, "chave": f"{ritmo['chave']}:{dias_atras}"},
                                        outro], vistos=[]))  # fmt: skip
    await session.flush()
    avisos = await envio._avisos_da_semana(session, ag.gestor, hoje)
    # o de 3 dias atrás segura o aviso; o de 9 dias atrás já pode voltar; pixel não entra
    assert avisos == {f"{ritmo['chave']}:3"}
