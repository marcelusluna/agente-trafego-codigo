"""Fase E: pausar, reativar, mudar orçamento e duplicar com proposta, confirmação,
conferência na Meta, registro e Desfazer. Banco de verdade, Meta e LLM falsos."""

from datetime import timedelta
from decimal import Decimal

import pytest
from llm_falso import FakeLLM
from sqlalchemy import select
from test_contas import LIMITES
from test_criativo import AGORA, MetaEscrita, ag, cifrador, pronto  # noqa: F401

from agente_trafego.db import contas as repo_contas
from agente_trafego.db.models import AcaoExecutada, StatusAcao
from agente_trafego.escrita import ajustes
from agente_trafego.escrita.comum import SO_CONSULTA
from agente_trafego.grafos.comando.pedido import Pedido, TipoPedido
from agente_trafego.grafos.entrada.grafo import Contexto, processar
from agente_trafego.integracoes.meta.cliente import ErroMeta


class MetaAjustes(MetaEscrita):
    def __init__(self, contas):
        super().__init__(contas)
        self.status = {"a1": "ACTIVE", "a2": "ACTIVE", "a3": "ACTIVE", "s1": "ACTIVE",
                       "s2": "ACTIVE", "c1": "ACTIVE"}  # fmt: skip
        self.orcamentos = {"s1": Decimal(25), "s2": Decimal(15)}
        self.escritas = []

    async def estado_objeto(self, ref):
        o = self.orcamentos.get(ref.externo_id)
        return {"status": self.status.get(ref.externo_id), "efetivo": None,
                "orcamento": str(o) if o is not None else None}  # fmt: skip

    async def alterar_status(self, ref, status):
        self.escritas.append(("status", ref.externo_id, status.value))
        self.status[ref.externo_id] = "ACTIVE" if status.value == "ativo" else "PAUSED"

    async def alterar_orcamento(self, ref, valor):
        self.escritas.append(("orcamento", ref.externo_id, valor))
        self.orcamentos[ref.externo_id] = valor

    async def duplicar(self, ref):
        if ref.tipo.value == "campanha":
            raise ErroMeta("não")
        self.escritas.append(("duplicar", ref.externo_id))
        self.status["copia1"] = "PAUSED"
        return "copia1"


@pytest.fixture
async def meta(session, ag, cifrador):  # noqa: F811
    from test_contas import meta as conta_meta
    from test_criativo import _conectar

    fake = MetaAjustes([conta_meta("5511901")])
    await _conectar(session, ag.gestor, cifrador, fake)
    return fake


async def falar(session, usuario, llm, ctx, texto, pedido=None, agora=AGORA):
    if pedido is not None:
        llm.pedidos.append(pedido)
    return await processar(session, usuario, texto, agora=agora, ctx=ctx)


def _ctx(cif, fake, ativa=True):
    return Contexto(llm=FakeLLM(), cifrador=cif, fabrica=fake, escrita_ativa=ativa)


def alterar(objeto, acao, **kw):
    return Pedido(tipo=TipoPedido.ALTERAR, conta="c1", objeto=objeto, acao=acao, **kw)


async def test_pausar_mostra_numeros_alerta_e_desfaz(session, ag, meta, cifrador):  # noqa: F811
    ctx = _ctx(cifrador, meta)
    proposta = await falar(session, ag.gestor, ctx.llm, ctx, "pausa o ad 16",
                           alterar("01 - Ad 16 - BLACK 04", "pausar"))  # fmt: skip
    texto = " ".join(proposta.textos)
    assert 'Pausar o anúncio "01 - Ad 16 - BLACK 04"' in texto
    assert "gastou R$ 140,00 nos últimos 7 dias" in texto and "35 conversas" in texto
    assert "é o que mais traz conversas" in texto
    assert [b.id for b in proposta.botoes] == [ajustes.CONFIRMAR, ajustes.CANCELAR]
    assert meta.escritas == []

    feito = await processar(session, ag.gestor, ajustes.CONFIRMAR, agora=AGORA, ctx=ctx)
    assert feito.textos[0].startswith('Pausei o anúncio "01 - Ad 16 - BLACK 04"')
    assert [b.id for b in feito.botoes] == [ajustes.DESFAZER]
    assert meta.status["a1"] == "PAUSED"
    acao = await session.scalar(select(AcaoExecutada))
    assert acao.status == StatusAcao.OK and acao.tipo == "pausar"
    assert acao.estado_antes["status"] == "ACTIVE"

    desfeito = await processar(session, ag.gestor, ajustes.DESFAZER,
                               agora=AGORA + timedelta(minutes=20), ctx=ctx)  # fmt: skip
    assert desfeito.textos[0].startswith("Desfeito") and meta.status["a1"] == "ACTIVE"
    de_novo = await processar(session, ag.gestor, ajustes.DESFAZER,
                              agora=AGORA + timedelta(minutes=21), ctx=ctx)  # fmt: skip
    assert "já foi desfeito" in de_novo.textos[0]
    assert len([e for e in meta.escritas if e[0] == "status"]) == 2


async def test_desfazer_vence_em_30_minutos(session, ag, meta, cifrador):  # noqa: F811
    ctx = _ctx(cifrador, meta)
    await falar(session, ag.gestor, ctx.llm, ctx, "pausa", alterar("Público Frio", "pausar"))
    await processar(session, ag.gestor, ajustes.CONFIRMAR, agora=AGORA, ctx=ctx)
    saida = await processar(session, ag.gestor, ajustes.DESFAZER,
                            agora=AGORA + timedelta(minutes=31), ctx=ctx)  # fmt: skip
    assert saida.textos == [ajustes.VENCEU] and meta.status["s2"] == "PAUSED"


async def test_orcamento_grande_avisa_aprendizado_e_projeta(session, ag, meta, cifrador):  # noqa: F811
    ctx = _ctx(cifrador, meta)
    proposta = await falar(session, ag.gestor, ctx.llm, ctx, "sobe 50% no público quente",
                           alterar("Público Quente", "orcamento", orcamento_percentual=50))  # fmt: skip
    texto = " ".join(proposta.textos)
    assert "de R$ 25,00 para R$ 37,50 por dia" in texto
    assert "reiniciar o aprendizado" in texto and "R$ 30,00 agora" in texto
    assert "sai de cerca de" in texto
    feito = await processar(session, ag.gestor, ajustes.CONFIRMAR, agora=AGORA, ctx=ctx)
    assert "de R$ 25,00 para R$ 37,50" in feito.textos[0]
    assert meta.orcamentos["s1"] == Decimal("37.50")


async def test_orcamento_de_anuncio_vai_para_o_conjunto(session, ag, meta, cifrador):  # noqa: F811
    ctx = _ctx(cifrador, meta)
    proposta = await falar(session, ag.gestor, ctx.llm, ctx, "coloca 30 no ad 9",
                           alterar("02 - Ad 09 - FRIO", "orcamento", orcamento_valor=30))  # fmt: skip
    texto = " ".join(proposta.textos)
    assert 'orçamento do conjunto "Público Frio" de R$ 15,00 para R$ 30,00' in texto
    assert "vale para tudo o que está dentro dele" in texto


async def test_orcamento_mudado_por_fora_nao_e_sobrescrito(session, ag, meta, cifrador):  # noqa: F811
    ctx = _ctx(cifrador, meta)
    await falar(session, ag.gestor, ctx.llm, ctx, "coloca 30",
                alterar("Público Quente", "orcamento", orcamento_valor=30))  # fmt: skip
    meta.orcamentos["s1"] = Decimal(40)  # alguém mexeu no Gerenciador nesse meio-tempo
    saida = await processar(session, ag.gestor, ajustes.CONFIRMAR, agora=AGORA, ctx=ctx)
    assert "mudou desde a proposta" in saida.textos[0]
    assert meta.orcamentos["s1"] == Decimal(40)
    assert (await session.scalar(select(AcaoExecutada))).status == StatusAcao.BLOQUEADA


async def test_teto_da_conta_bloqueia(session, ag, meta, cifrador):  # noqa: F811
    await repo_contas.salvar_regras(session, usuario=ag.coord, conta=ag.conta, limites=LIMITES)
    ctx = _ctx(cifrador, meta)
    saida = await falar(session, ag.gestor, ctx.llm, ctx, "coloca 600",
                        alterar("Público Quente", "orcamento", orcamento_valor=600))  # fmt: skip
    assert "passa do teto diário da conta (R$ 500,00)" in saida.textos[0]
    assert not saida.botoes


async def test_reativar_anuncio_criado_pela_ia_fica_com_o_gestor(session, ag, meta, cifrador):  # noqa: F811
    meta.status["a3"] = "PAUSED"
    from agente_trafego.db import anuncios as repo_anuncios
    from agente_trafego.integracoes import base

    await repo_anuncios.gravar_objetos(session, ag.conta, [base.ObjetoAnuncioDados(
        base.TipoObjeto.ANUNCIO, "a3", "s2", "02 - Ad 09 - FRIO", "paused")])  # fmt: skip
    session.add(AcaoExecutada(organizacao_id=ag.org.id, chave_idempotencia="x",
                              conta_id=ag.conta.id, tipo="criar_anuncio", origem="comando",
                              objeto_externo_id="a3", pedido={}, status=StatusAcao.OK))  # fmt: skip
    await session.flush()
    ctx = _ctx(cifrador, meta)
    saida = await falar(session, ag.gestor, ctx.llm, ctx, "ativa o ad 9",
                        alterar("02 - Ad 09 - FRIO", "reativar"))  # fmt: skip
    assert "foi criado por mim" in saida.textos[0] and not saida.botoes


async def test_duplicar_conjunto_avisa_leilao_e_cria_pausado(session, ag, meta, cifrador):  # noqa: F811
    ctx = _ctx(cifrador, meta)
    proposta = await falar(session, ag.gestor, ctx.llm, ctx, "duplica o público quente",
                           alterar("Público Quente", "duplicar"))  # fmt: skip
    assert "mesmo leilão" in " ".join(proposta.textos)
    feito = await processar(session, ag.gestor, ajustes.CONFIRMAR, agora=AGORA, ctx=ctx)
    assert "cópia está pausada" in feito.textos[0] and feito.link
    assert not feito.botoes  # duplicar não tem Desfazer
    assert ("duplicar", "s1") in meta.escritas


async def test_assistente_nao_executa(session, ag, meta, cifrador):  # noqa: F811
    ctx = _ctx(cifrador, meta)
    saida = await falar(session, ag.assistente, ctx.llm, ctx, "pausa",
                        alterar("Público Frio", "pausar"))  # fmt: skip
    assert saida.textos == [SO_CONSULTA] and meta.escritas == []


async def test_pedido_sem_acao_conhecida_explica_o_que_faz(session, ag, meta, cifrador):  # noqa: F811
    ctx = _ctx(cifrador, meta)
    saida = await falar(session, ag.gestor, ctx.llm, ctx, "cria uma campanha nova",
                        Pedido(tipo=TipoPedido.ALTERAR, conta="c1"))  # fmt: skip
    assert saida.textos == [ajustes.NAO_FACO]


async def test_mudar_de_assunto_larga_a_proposta(session, ag, meta, cifrador):  # noqa: F811
    ctx = _ctx(cifrador, meta)
    await falar(session, ag.gestor, ctx.llm, ctx, "pausa", alterar("Público Frio", "pausar"))
    await falar(session, ag.gestor, ctx.llm, ctx, "como está a conta?",
                Pedido(tipo=TipoPedido.CONVERSA))  # fmt: skip
    saida = await processar(session, ag.gestor, ajustes.CONFIRMAR, agora=AGORA, ctx=ctx)
    assert saida.textos == [ajustes.VENCEU] and meta.escritas == []


async def test_duplicar_anuncio_avisa_automacao_herdada(session, ag, meta, cifrador):  # noqa: F811
    meta.ligadas = ["variações de texto"]
    ctx = _ctx(cifrador, meta)
    await falar(session, ag.gestor, ctx.llm, ctx, "duplica o ad 16",
                alterar("01 - Ad 16 - BLACK 04", "duplicar"))  # fmt: skip
    feito = await processar(session, ag.gestor, ajustes.CONFIRMAR, agora=AGORA, ctx=ctx)
    assert "variações de texto" in feito.textos[1]
