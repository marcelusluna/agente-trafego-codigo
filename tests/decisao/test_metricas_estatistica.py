import math
from datetime import date

import pytest
from fabrica import HOJE, D, dias

from agente_trafego.decisao import estatistica as est
from agente_trafego.decisao.metricas import (
    Totais,
    agregar,
    comparar_por_destino,
    funil,
    janela,
    por_dia,
    tendencia_ctr,
)
from agente_trafego.decisao.tipos import Tipo

# --- métricas ---


def test_janela_termina_ontem_e_desloca():
    assert janela(HOJE, 7) == (date(2026, 12, 3), date(2026, 12, 9))
    assert janela(HOJE, 7, deslocamento=7) == (date(2026, 11, 26), date(2026, 12, 2))


def test_taxas_sem_denominador_sao_none():
    t = Totais()
    assert (t.ctr, t.cpm, t.cpc, t.cpa, t.roas, t.frequencia, t.taxa_conversao) == (None,) * 7


def test_agregar_por_nivel_e_taxas():
    linhas = dias(n=7, gasto=10, conversoes=2, impressoes=1000, cliques=20, alcance=500, receita=50)
    linhas += dias("a2", "s2", "c1", n=7, gasto=5, conversoes=0)
    conta = agregar(linhas, *janela(HOJE, 7))["conta"]
    assert conta.gasto == D(105) and conta.conversoes == D(14)
    a1 = agregar(linhas, *janela(HOJE, 7), Tipo.ANUNCIO)["a1"]
    assert a1.ctr == 0.02 and a1.cpm == 10.0 and a1.cpc == 0.5 and a1.cpa == 5.0
    assert a1.roas == 5.0 and a1.frequencia == 2.0 and a1.taxa_conversao == 0.1
    assert set(agregar(linhas, *janela(HOJE, 7), Tipo.CONJUNTO)) == {"s1", "s2"}
    assert set(agregar(linhas, *janela(HOJE, 7), Tipo.CAMPANHA)) == {"c1"}
    assert len(por_dia(linhas, *janela(HOJE, 3))) == 3


def test_tendencia_ctr():
    caindo = dias(n=7, cliques=lambda i: 40 - 4 * i)
    assert tendencia_ctr(caindo, HOJE) < 0
    assert tendencia_ctr(dias(n=7, cliques=20), HOJE) == 0.0
    assert tendencia_ctr(dias(n=2), HOJE) is None
    assert tendencia_ctr(dias(n=7, cliques=0), HOJE) is None


def test_funil_taxas_e_custos():
    linhas = dias(n=1, gasto=100, cliques=100, cliques_link=80,
                  acoes={"landing_page_view": 40, "omni_add_to_cart": 10,
                         "omni_view_content": 20, "omni_purchase": 2, "lead": 4})  # fmt: skip
    t = agregar(linhas, *janela(HOJE, 1))["conta"]
    f = funil(t)
    assert f.taxas["chegada/clique_link"] == 0.5
    assert f.taxas["carrinho/visualizacao"] == 0.5
    assert f.taxas["lead/chegada"] == 0.1
    assert f.custos["compra"] == 50.0
    assert "checkout" not in f.quantidades


def test_etapa_usa_acao_quando_nao_ha_clique_no_link():
    t = Totais(acoes={"link_click": D(7)})
    assert t.etapa("clique_link") == D(7)
    assert t.etapa("compra") is None


def test_compara_paginas_de_destino():
    a = agregar(dias("a1", n=1, cliques=100, acoes={"landing_page_view": 90}), *janela(HOJE, 1),
                Tipo.ANUNCIO)  # fmt: skip
    b = agregar(dias("a2", n=1, cliques=100, acoes={"landing_page_view": 30}), *janela(HOJE, 1),
                Tipo.ANUNCIO)  # fmt: skip
    r = comparar_por_destino(a | b, {"a1": "https://x", "a2": "https://y", "a3": None})
    assert r["https://x"]["taxa_chegada"] == 0.9 and r["https://y"]["taxa_chegada"] == 0.3


# --- estatística ---


def test_prior_sem_dados_e_conversoes_aumentam_a_confianca():
    # Sem dado: P(λ > 1/alvo) com Gamma(1, alvo) = e^-1.
    assert est.prob_cpa_abaixo(D(0), D(0), D(10), alvo_cpa=D(10)) == pytest.approx(math.exp(-1))
    pouco = est.prob_cpa_abaixo(D(30), D(5), D(10), alvo_cpa=D(10))  # CPA 6, pouco dado
    no_alvo = est.prob_cpa_abaixo(D(50), D(5), D(10), alvo_cpa=D(10))
    assert 0.3 < no_alvo < 0.6
    muito = est.prob_cpa_abaixo(D(600), D(100), D(10), alvo_cpa=D(10))  # CPA 6, muito dado
    ruim = est.prob_cpa_abaixo(D(500), D(10), D(10), alvo_cpa=D(10))
    assert muito > pouco > 0.5 > ruim


def test_roas():
    kw = {"ticket_medio_conta": None, "alvo_roas": D(3)}
    assert est.prob_roas_acima(D(100), D(0), D(0), D(3), **kw) == 0.0
    bom = est.prob_roas_acima(D(100), D(10), D(600), D(3), **kw)
    ruim = est.prob_roas_acima(D(100), D(2), D(100), D(3), **kw)
    assert bom > 0.9 and ruim < 0.1
    sem_conv = est.prob_roas_acima(D(100), D(0), D(0), D(3), ticket_medio_conta=D(50),
                                   alvo_roas=D(3))  # fmt: skip
    assert 0 <= sem_conv < 0.1


def test_ab_deterministico():
    p1 = est.prob_b_melhor(10, 1000, 30, 1000)
    assert p1 == est.prob_b_melhor(10, 1000, 30, 1000) and p1 > 0.99
    assert est.prob_b_melhor(30, 1000, 10, 1000) < 0.01
    with pytest.raises(ValueError):
        est.prob_b_melhor(5, 3, 1, 1)
    assert est.teste_encerrado(0.97, D(1), D(100)) and est.teste_encerrado(0.5, D(100), D(100))
    assert not est.teste_encerrado(0.5, D(10), D(100))


def test_variacao_significativa():
    assert est.variacao_significativa(D(0), D(0), D(100), D(5)) == (False, 1.0)
    sig, p = est.variacao_significativa(D(1000), D(100), D(1000), D(30))
    assert sig and p < 0.001
    sig, p = est.variacao_significativa(D(1000), D(10), D(1000), D(11))
    assert not sig and p > 0.5
