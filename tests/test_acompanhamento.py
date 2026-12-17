# ruff: noqa: F811
"""Acompanhamento: problema, solução, prazo, retorno e próxima opção. Banco de verdade;
detecção controlada (a função que decide o retorno recebe os itens do dia)."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from llm_falso import FakeLLM
from sqlalchemy import select
from test_criativo import MetaEscrita, ag, cifrador, pronto  # noqa: F401
from test_resumo import WhatsAppResumo, _entrada

from agente_trafego.db.models import Acompanhamento
from agente_trafego.grafos.entrada.grafo import Contexto, processar
from agente_trafego.resumo import acompanhamento as ac
from agente_trafego.resumo import envio
from agente_trafego.resumo.deteccao import Item

AGORA = datetime(2026, 12, 10, 11, 10, tzinfo=UTC)  # 8h10 em Brasília
HOJE = date(2026, 12, 10)


def _custo(ag, anuncio="a1"):
    return Item(f"custo_alto:{anuncio}", "custo_alto", str(ag.conta.id), "Cliente X",
                "*Cliente X*: custo dobrou. Pausar ele?", Decimal(40),
                {"acao": "pausar", "objeto": {"id": anuncio, "nome": "Ad 16", "tipo": "anuncio"}},
                [anuncio], {"cpa": "20", "gasto3": "300"})  # fmt: skip


@pytest.fixture(autouse=True)
async def com_telefone(session, ag):
    ag.gestor.telefone_whatsapp = "5527911112222"
    await session.flush()


def _ctx(cifrador, fake):
    return Contexto(llm=FakeLLM(), cifrador=cifrador, fabrica=fake, escrita_ativa=True)


async def _resumo_com(session, monkeypatch, ag, itens, quando=AGORA):
    """Manda o resumo do dia com esses itens detectados (o resto do montar é o de verdade)."""
    monkeypatch.setattr(envio, "detectar", lambda *a, **k: list(itens))
    await _entrada(session, ag.gestor, quando - timedelta(hours=5))
    wa = WhatsAppResumo()
    await envio.enviar_resumos(session, wa, quando)
    return wa


async def test_vou_resolver_combina_e_segura_o_alerta_ate_o_dia(session, pronto, cifrador,
                                                                monkeypatch):  # fmt: skip
    ag, fake = pronto
    await _resumo_com(session, monkeypatch, ag, [_custo(ag)])
    saida = await processar(
        session, ag.gestor, "resumo:visto:0", agora=AGORA, ctx=_ctx(cifrador, fake)
    )
    assert saida.textos == [("Combinado. No dia 13/12 eu confiro se o custo voltou ao normal e te "
                            "conto no resumo da manhã.")]  # fmt: skip
    a = await session.scalar(select(Acompanhamento))
    assert (a.status, a.passo, a.reavaliar_em) == ("aberto", 0, date(2026, 12, 13))
    # no dia seguinte o problema continua, mas ainda não é o dia de conferir: não repete
    wa = await _resumo_com(session, monkeypatch, ag, [_custo(ag, "a2")], AGORA + timedelta(days=1))
    assert all("custo dobrou" not in m[1] for m in wa.enviadas)


async def test_no_dia_nao_resolveu_traz_o_proximo_passo(session, pronto, cifrador, monkeypatch):
    ag, fake = pronto
    await _resumo_com(session, monkeypatch, ag, [_custo(ag)])
    await processar(session, ag.gestor, "resumo:visto:0", agora=AGORA, ctx=_ctx(cifrador, fake))
    dia = AGORA + timedelta(days=3)
    wa = await _resumo_com(session, monkeypatch, ag, [_custo(ag, "a2")], dia)
    texto, botoes = wa.enviadas[0][1], wa.enviadas[0][2]
    assert "retorno do que combinamos em 10/12 (pausar o anúncio que mais puxava o custo)" in texto
    assert "Não resolveu. Próximo passo: subir 2 criativos novos" in texto
    assert "custo dobrou" not in texto and len(wa.enviadas) == 1  # o retorno substitui o alerta
    assert [t for _, t in botoes] == ["Vou resolver", "Outra opção"]
    a = await session.scalar(select(Acompanhamento))
    assert (a.status, a.passo) == ("proposto", 1)
    feito = await processar(session, ag.gestor, botoes[0][0], agora=dia, ctx=_ctx(cifrador, fake))
    assert "No dia 16/12 eu confiro" in feito.textos[0]
    assert (a.status, a.reavaliar_em) == ("aberto", date(2026, 12, 16))


async def test_no_dia_resolvido_encerra(session, pronto, cifrador, monkeypatch):
    ag, fake = pronto
    await _resumo_com(session, monkeypatch, ag, [_custo(ag)])
    await processar(session, ag.gestor, "resumo:visto:0", agora=AGORA, ctx=_ctx(cifrador, fake))
    wa = await _resumo_com(session, monkeypatch, ag, [], AGORA + timedelta(days=3))
    assert "Resolvido, encerrei esse ponto." in wa.enviadas[0][1]
    a = await session.scalar(select(Acompanhamento))
    assert a.status == "resolvido"
    # o mesmo problema voltando depois é alerta novo
    wa = await _resumo_com(session, monkeypatch, ag, [_custo(ag)], AGORA + timedelta(days=11))
    assert "custo dobrou" in wa.enviadas[0][1]


async def test_outra_opcao_ate_acabar_a_escada(session, pronto, cifrador, monkeypatch):
    ag, fake = pronto
    await _resumo_com(session, monkeypatch, ag, [_custo(ag)])
    ctx = _ctx(cifrador, fake)
    s1 = await processar(session, ag.gestor, "resumo:outra:0", agora=AGORA, ctx=ctx)
    assert s1.textos[0].startswith("Outra opção para o custo alto na *Cliente X*: subir 2")
    a = await session.scalar(select(Acompanhamento))
    ids = [b.id for b in s1.botoes]
    s2 = await processar(session, ag.gestor, ids[1], agora=AGORA, ctx=ctx)
    assert "revisar público e verba" in s2.textos[0]
    s3 = await processar(session, ag.gestor, s2.botoes[1].id, agora=AGORA, ctx=ctx)
    assert "olhar fora dos anúncios" in s3.textos[0] and len(s3.botoes) == 1  # último degrau
    a.passo = 3
    s4 = await processar(session, ag.gestor, f"acomp:outra:{a.id}", agora=AGORA, ctx=ctx)
    assert "Essas eram as opções" in s4.textos[0] and a.status == "esgotado"


async def test_escada_acabou_no_retorno(session, pronto, cifrador, monkeypatch):
    ag, fake = pronto
    await _resumo_com(session, monkeypatch, ag, [_custo(ag)])
    await processar(session, ag.gestor, "resumo:visto:0", agora=AGORA, ctx=_ctx(cifrador, fake))
    a = await session.scalar(select(Acompanhamento))
    a.passo = 3
    wa = await _resumo_com(session, monkeypatch, ag, [_custo(ag)], AGORA + timedelta(days=3))
    assert "já tentamos os caminhos" in wa.enviadas[0][1] and a.status == "esgotado"


def test_metrica_do_retorno_compara_o_custo(monkeypatch):
    a = Acompanhamento(tipo="custo_alto", contexto={"base": {"cpa": "20"}})
    dados = SimpleNamespace(evento_conversao=None)
    monkeypatch.setattr(ac, "custo_recente", lambda d: (Decimal(13), Decimal(260)))
    assert "foi de R$ 20,00 para R$ 13,00 nos últimos 3 dias" in ac._metrica(a, dados)
    monkeypatch.setattr(ac, "custo_recente", lambda d: (None, Decimal(300)))
    assert "R$ 300,00 sem nenhum resultado" in ac._metrica(a, dados)


async def test_combinado_na_conversa_pergunta_se_resolveu(session, pronto, cifrador, monkeypatch):
    ag, fake = pronto
    a = await ac.combinar_livre(session, ag.gestor, ag.conta, "público saturado",
                                "trocar o público para envolvimento de 30 dias", 2, HOJE)  # fmt: skip
    wa = await _resumo_com(session, monkeypatch, ag, [], AGORA + timedelta(days=2))
    assert "combinamos trocar o público" in wa.enviadas[0][1] and "Resolveu?" in wa.enviadas[0][1]
    assert [t for _, t in wa.enviadas[0][2]] == ["Resolveu", "Não resolveu"]
    saida = await processar(session, ag.gestor, f"acomp:nao:{a.id}",
                            agora=AGORA + timedelta(days=2), ctx=_ctx(cifrador, fake))  # fmt: skip
    assert "proponho outro caminho" in saida.textos[0] and a.status == "nao_resolvido"
    texto = await ac.para_o_copiloto(session, ag.conta, HOJE + timedelta(days=2))
    assert "público saturado: trocar o público" in texto and "nao_resolvido" in texto


async def test_previa_nao_muda_nada(session, pronto, cifrador, monkeypatch):
    ag, fake = pronto
    await _resumo_com(session, monkeypatch, ag, [_custo(ag)])
    await processar(session, ag.gestor, "resumo:visto:0", agora=AGORA, ctx=_ctx(cifrador, fake))
    monkeypatch.setattr(envio, "detectar", lambda *a, **k: [])
    itens, _, _ = await envio.montar(session, ag.gestor, AGORA + timedelta(days=3))
    assert itens[0].acomp["status"] == "resolvido"
    a = await session.scalar(select(Acompanhamento))
    assert a.status == "aberto"


async def test_resumo_da_semana_conta_os_confirmados(session, pronto, cifrador, monkeypatch):
    from agente_trafego.resumo import semanal

    ag, fake = pronto
    await _resumo_com(session, monkeypatch, ag, [_custo(ag)])
    await processar(session, ag.gestor, "resumo:visto:0", agora=AGORA, ctx=_ctx(cifrador, fake))
    await _resumo_com(session, monkeypatch, ag, [], AGORA + timedelta(days=3))
    g = await semanal._gestor(session, ag.gestor, HOJE, HOJE + timedelta(days=6))
    assert g.confirmados == 1 and g.apontados == 1
