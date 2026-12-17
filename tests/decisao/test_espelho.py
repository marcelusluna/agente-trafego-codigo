from fabrica import HOJE, D, anuncio, campanha, conjunto, dados, dias

from agente_trafego.decisao.espelho import (
    CONVERSA,
    espelho,
    resultado_do_conjunto,
    totais_por_resultado,
)
from agente_trafego.decisao.metricas import janela

PERIODO = janela(HOJE, 7)


def test_resultado_segue_o_objetivo_de_otimizacao():
    assert resultado_do_conjunto(conjunto(evento_otimizacao="CONVERSATIONS"))[0] == CONVERSA
    pixel = conjunto(evento_otimizacao="OFFSITE_CONVERSIONS", evento_pixel_otimizado="PURCHASE")
    assert resultado_do_conjunto(pixel) == ("offsite_conversion.fb_pixel_purchase", "compras")
    outro = conjunto(evento_otimizacao="OFFSITE_CONVERSIONS", evento_pixel_otimizado="X_Y")
    assert resultado_do_conjunto(outro)[1] == "eventos x_y do pixel"
    assert resultado_do_conjunto(conjunto(evento_otimizacao="OFFSITE_CONVERSIONS")) is None
    assert resultado_do_conjunto(conjunto(evento_otimizacao="VISIT_INSTAGRAM_PROFILE")) is None
    assert resultado_do_conjunto(conjunto()) is None
    assert resultado_do_conjunto(None) is None


def test_espelho_em_arvore_com_resultados_e_custos():
    objs = [
        campanha("c1"),
        conjunto("s1", "c1", orcamento=D(20), evento_otimizacao="CONVERSATIONS"),
        anuncio("a1", "s1"),
        anuncio("a2", "s1"),
        anuncio("a3", "s1", ativo=False),  # pausado e sem gasto: fica de fora
        conjunto("s2", "c1", orcamento=D(10), evento_otimizacao="IMPRESSIONS"),
        anuncio("a4", "s2"),
        campanha("c2", ativo=False, arquivado=True),  # sem gasto e arquivada: fica de fora
    ]
    linhas = (
        dias("a1", "s1", "c1", gasto=10, impressoes=1000, cliques=20, acoes={CONVERSA: 2})
        + dias("a2", "s1", "c1", gasto=5, acoes={CONVERSA: 0})
        + dias("a4", "s2", "c1", gasto=1, impressoes=500)
    )
    e = espelho(dados(objs, linhas), *PERIODO)
    assert [(x.objeto.id, x.nivel) for x in e] == [
        ("c1", 0), ("s1", 1), ("a1", 2), ("a2", 2), ("s2", 1), ("a4", 2)]  # fmt: skip
    por_id = {x.objeto.id: x for x in e}
    assert por_id["a1"].resultados == 14 and por_id["a1"].custo_por_resultado == 5
    assert por_id["a2"].resultados == 0 and por_id["a2"].custo_por_resultado is None
    assert por_id["s1"].gasto == D(105) and por_id["s1"].resultado == "conversas iniciadas"
    assert por_id["s2"].resultados == 3500
    # Conjuntos com resultados diferentes: a campanha não soma coisas diferentes.
    assert por_id["c1"].resultado == "vários" and por_id["c1"].resultados is None
    assert por_id["a1"].ctr == 0.02 and por_id["a1"].cpm == 10
    totais = totais_por_resultado(e)
    assert totais["conversas iniciadas"] == (D(14), D(105))
    assert totais["impressões"] == (D(3500), D(7))


def test_fora_do_periodo_e_sem_resultado_mapeado():
    objs = [campanha(), conjunto(evento_otimizacao="VISIT_INSTAGRAM_PROFILE"), anuncio()]
    e = espelho(dados(objs, dias(n=30, fim=HOJE.replace(day=1))), *PERIODO)
    assert all(x.gasto == 0 for x in e)  # gastos antigos não entram no período
    e = espelho(dados(objs, dias()), *PERIODO)
    assert e[1].resultado is None and e[1].resultados is None and e[1].ctr == 0.02
    assert totais_por_resultado(e) == {}
    vazio = espelho(dados([campanha(ativo=False)], []), *PERIODO)
    assert vazio == []
