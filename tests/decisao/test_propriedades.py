"""Testes por propriedade (critério de aceite da etapa 3).

Para qualquer conta gerada (estrutura, orçamentos, aprendizado, ajustes recentes, tetos,
estado da conta e números diários aleatórios):
1. nenhuma ação que o motor devolve viola a política da seção 8.6, conferida aqui por
   uma implementação independente, sem chamar `politica.violacoes`;
2. os mesmos dados geram sempre o mesmo resultado, mesmo em outra ordem;
3. (etapa 4) nenhuma ação atinge objeto protegido pelo gestor (nem filhos, nem pausa nos
   pais) nem repete no objeto uma sugestão que ele recusou.
"""

import random
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from fabrica import AGORA, HOJE, D, dados, regras
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from agente_trafego.decisao import causa
from agente_trafego.decisao.acoes import planejar_acoes, tipo_sugestao
from agente_trafego.decisao.classificacao import classificar_conta
from agente_trafego.decisao.politica import TipoAcao
from agente_trafego.decisao.tipos import (
    CENTAVO,
    EstadoConta,
    LinhaDia,
    Objeto,
    RestricaoGestor,
    Tipo,
)

dinheiro = st.integers(min_value=100, max_value=150_000).map(lambda c: Decimal(c) / 100)
orcamento = st.integers(min_value=100, max_value=20_000).map(lambda c: Decimal(c) / 100)
fracao = st.integers(min_value=5, max_value=60).map(lambda p: Decimal(p) / 100)


@st.composite
def regras_aleatorias(draw):
    teto = draw(dinheiro)
    return regras(
        alvo_cpa=draw(st.integers(1, 80).map(Decimal)),
        teto_orcamento_diario=teto,
        teto_orcamento_mensal=teto * draw(st.integers(1, 40)),
        aumento_max_24h=draw(fracao),
        reducao_max_24h=draw(fracao),
        intervalo_min_entre_ajustes_h=draw(st.integers(0, 96)),
    )


@st.composite
def conta_aleatoria(draw):
    r = draw(regras_aleatorias())
    objetos, linhas = [], []

    def extras(com_orcamento: bool):
        orc = draw(orcamento) if com_orcamento else None
        return {
            "ativo": draw(st.booleans()) or draw(st.booleans()),
            "orcamento": orc,
            "orcamento_24h_atras": (
                (orc * draw(st.integers(50, 150)) / 100).quantize(CENTAVO)
                if orc and draw(st.integers(0, 2)) == 0 else None
            ),
            "em_aprendizado": draw(st.integers(0, 5)) == 0,
            "ultimo_ajuste": (
                AGORA - timedelta(hours=draw(st.integers(0, 200)))
                if draw(st.integers(0, 2)) == 0 else None
            ),
        }  # fmt: skip

    for c in range(draw(st.integers(1, 2))):
        cbo = draw(st.booleans())
        cid = f"c{c}"
        objetos.append(Objeto(cid, Tipo.CAMPANHA, cid, **extras(cbo)))
        for s in range(draw(st.integers(1, 3))):
            sid = f"{cid}s{s}"
            objetos.append(Objeto(sid, Tipo.CONJUNTO, sid, pai_id=cid, **extras(not cbo)))
            for a in range(draw(st.integers(1, 3))):
                aid = f"{sid}a{a}"
                ext = extras(False)
                objetos.append(Objeto(aid, Tipo.ANUNCIO, aid, pai_id=sid, ativo=ext["ativo"],
                                      arquivado=draw(st.integers(0, 9)) == 0))  # fmt: skip
                gasto = draw(st.integers(0, 8000))  # centavos por dia, em média
                cpa = draw(st.integers(100, 10000))  # centavos
                ctr = draw(st.integers(1, 60))  # por mil
                for i in range(21):
                    g = gasto * draw(st.integers(0, 20)) // 10
                    imp = g // 2 + draw(st.integers(0, 50))
                    linhas.append(LinhaDia(
                        anuncio_id=aid, conjunto_id=sid, campanha_id=cid,
                        data=HOJE - timedelta(days=21 - i), gasto=Decimal(g) / 100,
                        impressoes=imp, alcance=max(imp // draw(st.integers(1, 6)), 0),
                        cliques=imp * ctr // 1000, cliques_link=imp * ctr // 1200,
                        conversoes=Decimal(g // cpa + draw(st.integers(0, 1)) * (g > 0)),
                    ))  # fmt: skip
    estado = EstadoConta(
        ativa=draw(st.integers(0, 9)) > 0,
        gasto_mes=draw(orcamento) * draw(st.integers(0, 30)),
        dias_restantes_mes=draw(st.integers(1, 31)),
        problema_pagamento=draw(st.integers(0, 19)) == 0,
    )
    return dados(objetos, linhas, estado=estado), r


def _confere_politica(d, r, plano):
    """Reimplementação independente da seção 8.6 sobre as ações aceitas."""
    por_id = {o.id: o for o in d.objetos}
    orcamentos = {o.id: o.orcamento for o in d.objetos if o.ativo and o.orcamento is not None}
    mexidos = []
    for a in plano.acoes:
        if a.tipo == TipoAcao.PEDIDO_CRIATIVO:
            continue
        assert d.estado.ativa and not d.estado.problema_pagamento, "6"
        o = por_id[a.objeto_id]
        assert o.ativo
        mexidos.append(a.objeto_id)
        if a.tipo == TipoAcao.PAUSAR:
            orcamentos.pop(o.id, None)
            continue
        novo = a.valor_novo
        assert isinstance(novo, Decimal) and novo > 0 and novo == novo.quantize(CENTAVO), "7"
        assert o.orcamento is not None and a.valor_atual == o.orcamento
        assert novo <= r.teto_orcamento_diario, "1"
        base = o.orcamento_24h_atras if o.orcamento_24h_atras is not None else o.orcamento
        assert novo <= base * (1 + r.aumento_max_24h), "3 aumento"
        assert novo >= base * (1 - r.reducao_max_24h), "3 redução"
        assert not o.em_aprendizado, "4"
        if o.ultimo_ajuste is not None:
            assert d.agora - o.ultimo_ajuste >= timedelta(hours=r.intervalo_min_entre_ajustes_h)
        if novo > o.orcamento:
            orcamentos[o.id] = novo
            projecao = d.estado.gasto_mes + sum(orcamentos.values()) * d.estado.dias_restantes_mes
            assert projecao <= r.teto_orcamento_mensal, "2"
        else:
            orcamentos[o.id] = novo
    assert len(mexidos) == len(set(mexidos)), "um objeto recebe no máximo uma ação"


CONFIG = settings(max_examples=500, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@CONFIG
@given(conta_aleatoria())
def test_nenhuma_acao_viola_a_politica(conta):
    d, r = conta
    plano = planejar_acoes(d, classificar_conta(d, r), r)
    _confere_politica(d, r, plano)
    for acao, erros in plano.bloqueadas:
        assert erros and acao not in plano.acoes


@CONFIG
@given(conta_aleatoria(), st.randoms(use_true_random=False))
def test_mesmos_dados_mesmo_resultado_em_qualquer_ordem(conta, rnd: random.Random):
    d, r = conta
    objetos, linhas = list(d.objetos), list(d.dias)
    rnd.shuffle(objetos)
    rnd.shuffle(linhas)
    d2 = dados(objetos, linhas, estado=d.estado)
    c1, c2 = classificar_conta(d, r), classificar_conta(d2, r)
    assert c1 == c2
    assert planejar_acoes(d, c1, r) == planejar_acoes(d2, c2, r)
    k1, k2 = causa.decompor(d), causa.decompor(d2)
    assert k1.fatores == k2.fatores and k1.mix == k2.mix and k1.eventos == k2.eventos
    assert k1.p_valor == k2.p_valor


def test_politica_barra_mesmo_quando_o_motor_quer():
    """Sanidade do teste acima: o gerador produz casos em que a política barra algo."""
    d = dados(
        [Objeto("c", Tipo.CAMPANHA, "c", ativo=True, orcamento=D(20), em_aprendizado=True),
         Objeto("s", Tipo.CONJUNTO, "s", pai_id="c", ativo=True),
         Objeto("a", Tipo.ANUNCIO, "a", pai_id="s", ativo=True)],
        [LinhaDia("a", "s", "c", HOJE - timedelta(days=k), gasto=D(20), impressoes=1000,
                  alcance=1000, cliques=20, cliques_link=20, conversoes=D(4))
         for k in range(1, 22)],
    )  # fmt: skip
    plano = planejar_acoes(d, classificar_conta(d, regras()), regras())
    assert plano.acoes == [] and plano.bloqueadas


@st.composite
def conta_com_restricoes(draw):
    d, r = draw(conta_aleatoria())
    ids = [o.id for o in d.objetos]
    tipos = st.sampled_from([None, None, "pausar", "aumentar_orcamento", "reduzir_orcamento",
                             "pedido_criativo"])  # fmt: skip
    restricoes = draw(st.lists(st.builds(RestricaoGestor, st.sampled_from(ids),
                                         st.just("gestor"), tipos), max_size=4))  # fmt: skip
    return replace(d, restricoes=tuple(restricoes)), r


def _linhagem(d, oid):
    out, atual = [], d.objeto(oid)
    while atual is not None:
        out.append(atual.id)
        atual = d.objeto(atual.pai_id) if atual.pai_id else None
    return out


@CONFIG
@given(conta_com_restricoes())
def test_nenhuma_acao_atinge_o_que_o_gestor_protegeu_ou_recusou(conta):
    d, r = conta
    plano = planejar_acoes(d, classificar_conta(d, r), r)
    protegidos = {x.objeto_id for x in d.restricoes if x.tipo_acao is None}
    recusas = {(x.objeto_id, x.tipo_acao) for x in d.restricoes if x.tipo_acao}
    for a in plano.acoes:
        assert not protegidos & set(_linhagem(d, a.objeto_id)), "ação em objeto protegido"
        if a.tipo == TipoAcao.PAUSAR:
            for p in protegidos:
                assert a.objeto_id not in _linhagem(d, p), "pausa no pai de objeto protegido"
        assert (a.objeto_id, tipo_sugestao(a)) not in recusas, "repetiu sugestão recusada"
    _confere_politica(d, r, plano)
