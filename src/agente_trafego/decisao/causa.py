"""Decomposição de causa (ARQUITETURA.md, seção 8.8): por que o CPA mudou?

1. CPA = CPM / (1000 x CTR x taxa de conversão). Em escala logarítmica a variação do CPA
   é exatamente a soma das variações dos fatores:
       ln(CPA1/CPA0) = ln(CPM1/CPM0) - ln(CTR1/CTR0) - ln(TC1/TC0)
   CPM fala de leilão e público, CTR de criativo e TC de oferta, página e rastreamento.
   A TC é aberta no funil quando há dados: clique no link / clique, chegada na página /
   clique no link e conversão / chegada.
2. Mix: a taxa de conversão por real da conta é a média das taxas dos objetos pesada
   pela fatia do gasto. A variação se divide em "a verba mudou de lugar" (mix) e "os
   objetos mudaram" (desempenho), e aponta os objetos que mais pesaram.
3. Eventos no período: alterações na conta (por tipo e por app), anúncios novos e queda
   dos eventos do pixel.
4. Ruído: se a mudança de conversões por real cabe no acaso (teste exato), o
   diagnóstico diz isso em vez de inventar causa.
"""

import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from agente_trafego.decisao.estatistica import variacao_significativa
from agente_trafego.decisao.metricas import Totais, agregar, janela
from agente_trafego.decisao.tipos import DadosConta, Tipo

ROTULOS = {
    "cpm": "leilão e público (CPM)",
    "ctr": "criativo (CTR)",
    "taxa_conversao": "conversão depois do clique",
    "clique_no_link": "cliques que vão para o link",
    "chegada": "chegada na página",
    "conversao_na_pagina": "conversão na página",
}


@dataclass(frozen=True)
class Fator:
    nome: str
    rotulo: str
    antes: float
    depois: float
    contribuicao: float  # em ln; soma das contribuições = ln(CPA1/CPA0)
    peso: float  # fatia da variação explicada (soma 1 em módulo)


@dataclass
class DiagnosticoCausa:
    periodo_atual: tuple[date, date]
    periodo_anterior: tuple[date, date]
    cpa_antes: float | None
    cpa_depois: float | None
    variacao_cpa: float | None  # 0,25 = subiu 25%
    dentro_do_ruido: bool
    p_valor: float
    fatores: list[Fator] = field(default_factory=list)
    mix: dict[str, Any] = field(default_factory=dict)
    eventos: dict[str, Any] = field(default_factory=dict)
    observacoes: list[str] = field(default_factory=list)


def _fator(nome: str, antes: float | None, depois: float | None, sinal: int):
    if not antes or not depois:
        return None
    return nome, antes, depois, sinal * math.log(depois / antes)


def _fatores(t0: Totais, t1: Totais) -> list[tuple[str, float, float, float]]:
    out = [_fator("cpm", t0.cpm, t1.cpm, +1), _fator("ctr", t0.ctr, t1.ctr, -1)]
    chegada0, chegada1 = t0.etapa("chegada"), t1.etapa("chegada")
    if chegada0 and chegada1 and t0.cliques_link and t1.cliques_link:
        out += [
            _fator("clique_no_link", t0.cliques_link / t0.cliques, t1.cliques_link / t1.cliques, -1),
            _fator("chegada", float(chegada0) / t0.cliques_link,
                   float(chegada1) / t1.cliques_link, -1),
            _fator("conversao_na_pagina", float(t0.conversoes / chegada0),
                   float(t1.conversoes / chegada1), -1),
        ]  # fmt: skip
    else:
        out.append(_fator("taxa_conversao", t0.taxa_conversao, t1.taxa_conversao, -1))
    return [f for f in out if f is not None]


def _mix(dados: DadosConta, p0, p1, nivel: Tipo) -> dict[str, Any]:
    """Divide a variação de conversões por real em mix de verba e desempenho."""
    a0, a1 = agregar(dados.dias, *p0, nivel), agregar(dados.dias, *p1, nivel)
    g0 = sum((t.gasto for t in a0.values()), start=0) or 0
    g1 = sum((t.gasto for t in a1.values()), start=0) or 0
    if not g0 or not g1:
        return {}
    efeitos = []
    total_mix = total_desemp = 0.0
    for oid in sorted(set(a0) | set(a1)):
        t0, t1 = a0.get(oid, Totais()), a1.get(oid, Totais())
        s0, s1 = float(t0.gasto / g0), float(t1.gasto / g1)
        r0 = float(t0.conversoes / t0.gasto) if t0.gasto else 0.0
        r1 = float(t1.conversoes / t1.gasto) if t1.gasto else r0
        mix, desemp = (s1 - s0) * r0, s1 * (r1 - r0)
        total_mix += mix
        total_desemp += desemp
        obj = dados.objeto(oid)
        efeitos.append({"objeto": oid, "nome": obj.nome if obj else oid, "fatia_antes": s0,
                        "fatia_depois": s1, "efeito_mix": mix, "efeito_desempenho": desemp})  # fmt: skip
    efeitos.sort(key=lambda e: (-(abs(e["efeito_mix"]) + abs(e["efeito_desempenho"])), e["objeto"]))
    return {
        "nivel": nivel.value,
        "efeito_mix": total_mix,  # conversões por real ganhas (+) ou perdidas (-)
        "efeito_desempenho": total_desemp,
        "principais": efeitos[:5],
    }


def _top(contagem: Counter, n: int) -> dict[str, int]:
    """Os n mais frequentes, com empate resolvido pelo nome (independe da ordem)."""
    return dict(sorted(contagem.items(), key=lambda kv: (-kv[1], kv[0]))[:n])


def _eventos(dados: DadosConta, p0, p1) -> dict[str, Any]:
    alteracoes = [a for a in dados.alteracoes if p1[0] <= a.ocorrida_em.date() <= p1[1]]
    novos = (
        agregar(dados.dias, *p1, Tipo.ANUNCIO).keys()
        - agregar(dados.dias, p0[0] - timedelta(days=28), p0[1], Tipo.ANUNCIO).keys()
    )

    def eventos_pixel(p):
        return sum(
            s.quantidade for s in dados.sinais if s.origem == "todas" and p[0] <= s.data <= p[1]
        )

    px0, px1 = eventos_pixel(p0), eventos_pixel(p1)
    return {
        "alteracoes": len(alteracoes),
        "alteracoes_por_tipo": _top(Counter(a.tipo for a in alteracoes), 8),
        "alteracoes_por_app": _top(Counter(a.app or "(sem app)" for a in alteracoes), 5),
        "anuncios_novos": len(novos),
        "eventos_pixel_antes": px0,
        "eventos_pixel_depois": px1,
    }  # fmt: skip


def decompor(dados: DadosConta, dias: int = 7) -> DiagnosticoCausa:
    """Compara os últimos `dias` dias com os `dias` anteriores."""
    p1 = janela(dados.hoje, dias)
    p0 = janela(dados.hoje, dias, deslocamento=dias)
    t0 = agregar(dados.dias, *p0).get("conta", Totais())
    t1 = agregar(dados.dias, *p1).get("conta", Totais())
    signif, p_valor = variacao_significativa(t0.gasto, t0.conversoes, t1.gasto, t1.conversoes)
    d = DiagnosticoCausa(
        periodo_atual=p1,
        periodo_anterior=p0,
        cpa_antes=t0.cpa,
        cpa_depois=t1.cpa,
        variacao_cpa=(t1.cpa / t0.cpa - 1) if t0.cpa and t1.cpa else None,
        dentro_do_ruido=not signif,
        p_valor=p_valor,
        eventos=_eventos(dados, p0, p1),
    )
    if not t0.conversoes or not t1.conversoes:
        d.observacoes.append("sem conversões em um dos períodos: só CPM e CTR são comparados")
    brutos = _fatores(t0, t1)
    total_abs = sum(abs(c) for *_, c in brutos) or 1.0
    d.fatores = sorted(
        (Fator(n, ROTULOS[n], a, b, c, abs(c) / total_abs) for n, a, b, c in brutos),
        key=lambda f: f.peso,
        reverse=True,
    )
    d.mix = _mix(dados, p0, p1, Tipo.CAMPANHA)
    if d.dentro_do_ruido:
        d.observacoes.append(
            f"a variação de conversões por real cabe no acaso (p = {p_valor:.2f}); "
            "trate os fatores como pista, não como causa"
        )
    px0, px1 = d.eventos["eventos_pixel_antes"], d.eventos["eventos_pixel_depois"]
    if px0 and px1 < px0 * 0.5:
        d.observacoes.append("os eventos do pixel caíram mais da metade: confira o rastreamento")
    return d
