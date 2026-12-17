"""Ritmo do mês: verba que estoura, verba que sobra e meta atrasada (resumo da manhã)."""

import dataclasses
from datetime import date

from fabrica import HOJE, D, anuncio, campanha, conjunto, dados, dias

from agente_trafego.resumo.deteccao import detectar
from agente_trafego.ritmo import calcular

# Hoje é 10/12: 9 dias passados, 22 pela frente contando hoje.
OBJS = [campanha(), conjunto("s1"), conjunto("s2"), anuncio("a1", "s1"), anuncio("a2", "s2")]


def _linhas(gasto=100, fim=None, conv1=5, conv2=1):
    kw = {"fim": fim} if fim else {}
    return (dias("a1", "s1", n=40, gasto=gasto, conversoes=conv1, **kw)
            + dias("a2", "s2", n=40, gasto=gasto, conversoes=conv2, **kw))  # fmt: skip


def _ritmo(d, **kw):
    return [i for i in detectar(d, conta_id="k1", conta_nome="Cliente X", **kw)
            if i.tipo in {"verba_estoura", "verba_sobra", "meta_atrasada"}]  # fmt: skip


def test_projecao_soma_o_mes_com_a_media_dos_ultimos_7_dias():
    r = calcular(dados(OBJS, _linhas()), D(5000), None)
    assert (r.dias_passados, r.restantes) == (9, 22)
    assert r.gasto == D(1800) and r.media7 == D(200) and r.projecao == D(6200)
    assert r.dia_estouro() == date(2026, 12, 25)  # faltam 3.200 a 200 por dia


def test_verba_que_vai_estourar_aponta_dia_e_conjuntos_mais_caros():
    [item] = _ritmo(dados(OBJS, _linhas()), verba=D(5000))
    assert item.tipo == "verba_estoura" and item.chave == "verba_estoura:k1:2026-12"
    assert "acaba no dia 25/12" in item.texto and "R$ 6.200,00" in item.texto
    assert "R$ 1.200,00 acima" in item.texto
    assert item.texto.index('"Conjunto s2"') < item.texto.index('"Conjunto s1"')  # mais caro antes
    assert item.em_jogo == D(1200) / 22


def test_verba_no_ritmo_nao_vira_aviso():
    assert _ritmo(dados(OBJS, _linhas()), verba=D(6200)) == []


def test_sobra_so_avisa_da_metade_do_mes_e_indica_o_conjunto_mais_barato():
    d = dados(OBJS, _linhas(gasto=50))
    assert _ritmo(d, verba=D(9000)) == []  # dia 10: cedo para falar de sobra
    tarde = dataclasses.replace(d, hoje=date(2026, 12, 20),
                                dias=tuple(_linhas(gasto=50, fim=date(2026, 12, 19))))  # fmt: skip
    [item] = _ritmo(tarde, verba=D(9000))
    assert item.tipo == "verba_sobra" and "vão sobrar uns R$ 5.900,00" in item.texto
    assert '"Conjunto s1" está a R$ 10,00' in item.texto


def test_meta_de_resultados_atrasada():
    d = dados(OBJS, _linhas())  # 6 resultados por dia: 54 até ontem, projeção 186
    [item] = _ritmo(d, meta=300)
    assert item.tipo == "meta_atrasada"
    assert "54" in item.texto and "186" in item.texto and "meta de 300" in item.texto
    assert _ritmo(d, meta=200) == []


def test_primeiro_dia_do_mes_nao_quebra():
    d = dataclasses.replace(dados(OBJS, _linhas()), hoje=date(2026, 12, 1),
                            dias=tuple(_linhas(fim=date(2026, 11, 30))))  # fmt: skip
    r = calcular(d, D(5000), None)
    assert r.gasto == 0 and r.restantes == 31
    assert _ritmo(d, verba=D(5000)) == []  # poucos dias para dizer que estoura


def test_sem_verba_nem_meta_nada_muda():
    assert _ritmo(dados(OBJS, _linhas())) == []
    assert HOJE.day == 10
