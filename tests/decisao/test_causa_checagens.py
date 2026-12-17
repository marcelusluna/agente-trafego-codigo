import math
from datetime import timedelta

import pytest
from fabrica import AGORA, HOJE, D, anuncio, campanha, conjunto, dados, dias, regras

from agente_trafego.decisao import causa, estrutura, rastreamento
from agente_trafego.decisao.prioridade import SituacaoConta, desvio_meta, priorizar
from agente_trafego.decisao.tipos import Alteracao, EstadoConta, Gravidade, SinalDia

# --- causa ---


def _dois_periodos(antes: dict, depois: dict, **kw):
    """14 dias: os 7 primeiros com `antes`, os 7 últimos com `depois`."""

    def campo(k):
        return lambda i: (antes if i < 7 else depois)[k]

    return dias(n=14, **{k: campo(k) for k in antes}, **kw)


def test_cpa_subiu_por_leilao():
    linhas = _dois_periodos(
        {"gasto": 10, "impressoes": 1000, "cliques": 20, "conversoes": 2},
        {"gasto": 20, "impressoes": 1000, "cliques": 20, "conversoes": 2},
    )
    d = causa.decompor(dados([campanha(), anuncio()], linhas))
    assert d.variacao_cpa == pytest.approx(1.0)
    assert d.fatores[0].nome == "cpm" and d.fatores[0].peso == pytest.approx(1.0)
    assert sum(f.contribuicao for f in d.fatores) == pytest.approx(math.log(2))
    assert d.dentro_do_ruido and any("acaso" in o for o in d.observacoes)  # mesmas conversões


def test_cpa_subiu_por_criativo_e_e_significativo():
    linhas = _dois_periodos(
        {"gasto": 100, "impressoes": 10000, "cliques": 300, "conversoes": 30},
        {"gasto": 100, "impressoes": 10000, "cliques": 100, "conversoes": 10},
    )
    d = causa.decompor(dados([], linhas))
    assert d.fatores[0].nome == "ctr" and not d.dentro_do_ruido


def test_funil_aberto_aponta_a_pagina():
    antes = {"gasto": 100, "impressoes": 10000, "cliques": 200, "conversoes": 20}
    linhas = _dois_periodos(antes, antes | {"conversoes": 10}, cliques_link=lambda i: 150,
                            acoes={"landing_page_view": lambda i: 100})  # fmt: skip
    d = causa.decompor(dados([], linhas))
    assert d.fatores[0].nome == "conversao_na_pagina"
    assert {f.nome for f in d.fatores} >= {"chegada", "clique_no_link"}


def test_ruido_sem_conversao_pixel_mix_e_eventos():
    linhas = _dois_periodos(
        {"gasto": 10, "impressoes": 1000, "cliques": 10, "conversoes": 1},
        {"gasto": 10, "impressoes": 1100, "cliques": 10, "conversoes": 0},
    ) + dias("a2", "s2", "c2", n=3, gasto=5, conversoes=0)  # anúncio novo
    sinais = [SinalDia(HOJE - timedelta(days=k), "px", "Lead", "todas", 100 if k > 7 else 10)
              for k in range(1, 15)]  # fmt: skip
    alts = [Alteracao("s1", "update_ad_set_budget", AGORA - timedelta(days=2), "Fulano", "Power Editor"),
            Alteracao("s1", "create_ad", AGORA - timedelta(days=3))]  # fmt: skip
    d = causa.decompor(dados([campanha(), campanha("c2")], linhas, sinais=sinais, alteracoes=alts))
    assert not d.dentro_do_ruido and d.variacao_cpa is None  # 7 conversões -> 0
    assert any("sem conversões" in o for o in d.observacoes)
    assert any("pixel" in o for o in d.observacoes)
    assert d.eventos["anuncios_novos"] == 1 and d.eventos["alteracoes"] == 2
    assert d.eventos["alteracoes_por_app"] == {"(sem app)": 1, "Power Editor": 1}
    assert d.mix["principais"][0]["objeto"] in {"c1", "c2"}


def test_sem_gasto_nao_quebra():
    d = causa.decompor(dados([], []))
    assert d.fatores == [] and d.mix == {}


# --- prioridade ---


def test_prioridade():
    urgente = SituacaoConta("a", "cpa", D(10), D(20), D(100), propostas_pendentes=2,
                            alerta_critico=True, dias_sem_revisao=30)  # fmt: skip
    tranquila = SituacaoConta("b", "cpa", D(10), D(8), D(50))
    [(primeira, nota, termos), (_, nota2, _)] = priorizar([tranquila, urgente])
    assert primeira.conta_id == "a" and nota == 100.0 and nota2 == 7.5
    assert termos["dias_sem_revisao"] == 1.0
    assert desvio_meta(SituacaoConta("x", "cpa", D(10), None, D(10))) == 1.0
    assert desvio_meta(SituacaoConta("x", "cpa", D(10), None, D(0))) == 0.0
    assert desvio_meta(SituacaoConta("x", "roas", D(4), D(2), D(10))) == 1.0
    assert desvio_meta(SituacaoConta("x", "roas", D(4), D(0), D(10))) == 1.0
    assert desvio_meta(SituacaoConta("x", "roas", D(4), D(5), D(10))) == 0.0
    assert priorizar([]) == []
    assert priorizar([tranquila], {"gasto_relativo": 0})[0][1] == 0.0


# --- rastreamento ---


def sinal(dias_atras, evento="Lead", origem="todas", qtd=10, qualidade=None):
    return SinalDia(HOJE - timedelta(days=dias_atras), "px", evento, origem, qtd, qualidade)


def codigos(achados):
    return {(a.codigo, a.gravidade) for a in achados}


def _conta_com_pixel(sinais, **kw):
    objs = [campanha(), conjunto(evento_otimizacao="OFFSITE_CONVERSIONS",
                                 evento_pixel_otimizado="PURCHASE"), anuncio()]  # fmt: skip
    return dados(objs, dias(n=28), sinais=sinais, **kw)


def test_rastreamento_evento_otimizado_sem_disparo_e_conversao_diferente():
    d = _conta_com_pixel([sinal(k, "Lead", "navegador") for k in range(1, 29)]
                         + [sinal(k) for k in range(1, 29)], evento_conversao="lead")  # fmt: skip
    c = codigos(rastreamento.checar(d))
    assert ("evento_otimizado_sem_disparo", Gravidade.CRITICO) in c
    assert ("otimizacao_diferente_da_conversao", Gravidade.CRITICO) in c
    assert ("sem_api_de_conversoes", Gravidade.IMPORTANTE) in c
    assert ("qualidade_correspondencia", Gravidade.SEM_DADOS) in c


def test_rastreamento_servidor_dedup_qualidade_e_externos():
    sinais = ([sinal(k, "Purchase", o, qualidade=D("4.5")) for k in range(1, 29)
               for o in ("todas", "navegador", "servidor")])  # fmt: skip
    d = _conta_com_pixel(sinais, evento_conversao="omni_purchase")
    c = codigos(rastreamento.checar(d))
    assert ("deduplicacao", Gravidade.SEM_DADOS) in c
    assert ("qualidade_correspondencia", Gravidade.IMPORTANTE) in c
    assert not {x for x, _ in c} & {"evento_otimizado_sem_disparo", "sem_api_de_conversoes",
                                     "otimizacao_diferente_da_conversao"}  # fmt: skip
    ext = rastreamento.DadosExternos(deduplicacao_ok=False, conversoes_informadas=D(100),
                                     taxa_lead_suspeito=0.5)  # fmt: skip
    c = codigos(rastreamento.checar(d, externos=ext))
    assert {("deduplicacao", Gravidade.CRITICO), ("conversoes_divergentes", Gravidade.IMPORTANTE),
            ("leads_suspeitos", Gravidade.IMPORTANTE)} <= c  # fmt: skip


def test_queda_brusca_de_eventos():
    sinais = [sinal(k, qtd=2 if k <= 3 else 100) for k in range(1, 29)]
    d = dados([], dias(n=28), sinais=sinais)
    assert ("queda_brusca_de_eventos", Gravidade.CRITICO) in codigos(rastreamento.checar(d))
    # Se os cliques também caíram, não é rastreamento.
    d2 = dados([], dias(n=28, cliques=lambda i: 1 if i >= 25 else 50), sinais=sinais)
    assert "queda_brusca_de_eventos" not in {a.codigo for a in rastreamento.checar(d2)}
    assert rastreamento.checar(dados([], [])) == []


def test_categorias():
    assert rastreamento.categoria_conversao(None) is None
    assert rastreamento.categoria_conversao("algo") is None
    assert rastreamento.categoria_otimizacao(None, None) is None
    assert rastreamento.categoria_otimizacao("CONVERSATIONS", None) == "mensagem"
    assert rastreamento.categoria_otimizacao("LINK_CLICKS", None) == "topo"


# --- estrutura ---


def test_estrutura():
    publico = {"geo_locations": {"countries": ["BR"], "cities": [{"key": "1"}]},
               "age_min": 25, "age_max": 45, "flexible_spec": [{"interests": [{"id": "9"}]}]}  # fmt: skip
    objs = [campanha(objetivo="OUTCOME_LEADS")]
    for i in range(4):
        objs.append(conjunto(f"s{i}", orcamento=D(20), publico=publico,
                             evento_otimizacao="LINK_CLICKS" if i == 0 else "LEAD_GENERATION",
                             em_aprendizado=i == 1))  # fmt: skip
    objs += [anuncio(f"a{i}{j}", f"s{i}") for i in range(4) for j in range(1 if i == 0 else 8)]
    alts = [Alteracao("s1", "update_ad_set_target_spec", AGORA - timedelta(days=d)) for d in (1, 2)]
    achados = estrutura.checar(dados(objs, [], alteracoes=alts), alvo_cpa=D(10))
    c = {a.codigo for a in achados}
    assert c == {"verba_insuficiente_para_aprender", "fragmentacao", "provavel_sobreposicao",
                 "poucos_anuncios", "anuncios_demais", "alteracoes_em_aprendizado",
                 "topo_em_campanha_de_conversao"}  # fmt: skip
    assert estrutura.checar(dados(objs, []), alvo_cpa=D(10), topo_justificado=True)
    assert "topo_em_campanha_de_conversao" not in {
        a.codigo for a in estrutura.checar(dados(objs, []), D(10), topo_justificado=True)
    }


def test_estrutura_usa_cpa_observado_e_cbo():
    objs = [campanha(orcamento=D(1000)), conjunto(), anuncio("a1"), anuncio("a2")]
    d = dados(objs, dias(gasto=10, conversoes=1, n=30))
    assert estrutura.checar(d, alvo_cpa=None) == []
    assert estrutura.similaridade({}, {"age_min": 20}) > 0
    assert estrutura.similaridade({"geo_locations": {}}, {}) == 1.0


def test_regras_padrao():
    assert regras().gasto_minimo_para_julgar == D(25)
    assert EstadoConta(ativa=True, gasto_mes=D(0), dias_restantes_mes=1).problema_pagamento is False
