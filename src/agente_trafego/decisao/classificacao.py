"""Classificação de anúncios (ARQUITETURA.md, seção 8.3).

Critérios em ordem; o primeiro que bater define o estado:
1. sem_dados: gasto de 7 dias abaixo do mínimo para julgar.
2. perdedor: P(CPA real < 1,3 x alvo) < 10%.
3. cansando (critério da Meta, "creative fatigue"): foi vencedor ou promissor nos últimos
   14 dias e o custo por resultado dos últimos 3 dias está em `multiplo_cpa_fadiga` (2x)
   ou mais do custo do próprio anúncio nos 14 dias anteriores. Para não confundir ruído
   com cansaço, só julga quando o gasto dos 3 dias pagaria esse múltiplo de resultados
   no custo histórico. Entre 1x e 2x a Meta chama de "limitado": vira só informação.
   CTR e tendência entram na justificativa, não na regra. Frequência não entra: a Meta
   não publica limite e o nosso alcance somado por dia a subestima.
4. vencedor: P(CPA real < alvo) > 80%.
5. promissor: o resto.

Com ROAS, a mesma lógica vale com ROAS acima do alvo. "Foi vencedor ou promissor" é
recalculado com os dados de cada um dos 14 dias anteriores (o motor não guarda estado).
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from agente_trafego.decisao import estatistica as est
from agente_trafego.decisao.metricas import Totais, agregar, janela, tendencia_ctr
from agente_trafego.decisao.regras import RegrasConta
from agente_trafego.decisao.tipos import DadosConta, LinhaDia, Tipo

FOLGA_PERDEDOR = Decimal("1.3")
P_PERDEDOR = 0.10
P_VENCEDOR = 0.80
DIAS_MEMORIA = 14


class Estado(StrEnum):
    SEM_DADOS = "sem_dados"
    PERDEDOR = "perdedor"
    CANSANDO = "cansando"
    VENCEDOR = "vencedor"
    PROMISSOR = "promissor"


@dataclass(frozen=True)
class Classificacao:
    anuncio_id: str
    estado: Estado
    justificativa: dict[str, Any] = field(default_factory=dict)


def _probabilidades(t: Totais, regras: RegrasConta, ticket_conta: Decimal | None):
    """(P de ser bom o bastante para não ser perdedor, P de bater o alvo)."""
    if regras.metrica_principal == "cpa":
        alvo = regras.alvo_cpa
        p_folga = est.prob_cpa_abaixo(t.gasto, t.conversoes, alvo * FOLGA_PERDEDOR, alvo_cpa=alvo)
        p_alvo = est.prob_cpa_abaixo(t.gasto, t.conversoes, alvo, alvo_cpa=alvo)
    else:
        alvo = regras.alvo_roas
        kw = {"ticket_medio_conta": ticket_conta, "alvo_roas": alvo}
        p_folga = est.prob_roas_acima(t.gasto, t.conversoes, t.receita, alvo / FOLGA_PERDEDOR, **kw)
        p_alvo = est.prob_roas_acima(t.gasto, t.conversoes, t.receita, alvo, **kw)
    return p_folga, p_alvo


def _estado_base(
    linhas: list[LinhaDia], regras: RegrasConta, hoje: date, ticket: Decimal | None
) -> tuple[Estado, dict[str, Any]]:
    """Critérios 1, 2, 4 e 5 (sem fadiga), na janela de 7 dias terminando ontem."""
    t = agregar(linhas, *janela(hoje, 7)).get("conta", Totais())
    info: dict[str, Any] = {"gasto_7d": t.gasto, "conversoes_7d": t.conversoes, "cpa_7d": t.cpa}
    if t.gasto < regras.gasto_minimo_para_julgar:
        info["gasto_minimo"] = regras.gasto_minimo_para_julgar
        return Estado.SEM_DADOS, info
    p_folga, p_alvo = _probabilidades(t, regras, ticket)
    info |= {"p_aceitavel": round(p_folga, 4), "p_bate_alvo": round(p_alvo, 4)}
    if p_folga < P_PERDEDOR:
        return Estado.PERDEDOR, info
    if p_alvo > P_VENCEDOR:
        return Estado.VENCEDOR, info
    return Estado.PROMISSOR, info


def classificar_anuncio(
    anuncio_id: str,
    linhas: list[LinhaDia],
    regras: RegrasConta,
    hoje: date,
    ticket_conta: Decimal | None = None,
) -> Classificacao:
    estado, info = _estado_base(linhas, regras, hoje, ticket_conta)
    if estado in (Estado.SEM_DADOS, Estado.PERDEDOR):
        return Classificacao(anuncio_id, estado, info)

    fadiga = _fadiga(linhas, regras, hoje, ticket_conta)
    info |= fadiga
    if fadiga["cansando"]:
        return Classificacao(anuncio_id, Estado.CANSANDO, info)
    return Classificacao(anuncio_id, estado, info)


def _fadiga(
    linhas: list[LinhaDia], regras: RegrasConta, hoje: date, ticket: Decimal | None
) -> dict[str, Any]:
    t3 = agregar(linhas, *janela(hoje, 3)).get("conta", Totais())
    t_hist = agregar(linhas, *janela(hoje, DIAS_MEMORIA, deslocamento=3)).get("conta", Totais())
    queda = None
    if t3.ctr is not None and t_hist.ctr:
        queda = 1 - t3.ctr / t_hist.ctr
    multiplo = regras.multiplo_cpa_fadiga
    cpa_hist = t_hist.gasto / t_hist.conversoes if t_hist.conversoes > 0 else None
    razao = None
    suficiente = False
    if cpa_hist:
        suficiente = t3.gasto >= multiplo * cpa_hist
        if t3.conversoes > 0:
            razao = (t3.gasto / t3.conversoes) / cpa_hist
        elif suficiente:
            razao = Decimal("Infinity")  # gastou o bastante e não converteu nada
    foi_bom = any(
        _estado_base(linhas, regras, hoje - timedelta(days=k), ticket)[0]
        in (Estado.VENCEDOR, Estado.PROMISSOR)
        for k in range(1, DIAS_MEMORIA + 1)
    )
    cansando = foi_bom and suficiente and razao is not None and razao >= multiplo
    return {
        "cansando": cansando,
        "limitado": bool(razao is not None and 1 < razao < multiplo),
        "cpa_3d_sobre_historico": None if razao is None or razao.is_infinite() else float(razao),
        "cpa_historico_14d": cpa_hist,
        "queda_ctr": queda,
        "tendencia_ctr": tendencia_ctr(linhas, hoje),
        "foi_bom_14d": foi_bom,
    }


def ticket_medio(dados: DadosConta) -> Decimal | None:
    t = agregar(dados.dias, *janela(dados.hoje, 30)).get("conta")
    if t is None or t.conversoes <= 0 or t.receita <= 0:
        return None
    return t.receita / t.conversoes


def classificar_conta(dados: DadosConta, regras: RegrasConta) -> dict[str, Classificacao]:
    """Classifica os anúncios não arquivados que gastaram nos últimos 14 dias."""
    inicio, _ = janela(dados.hoje, DIAS_MEMORIA + 7)
    por_anuncio: dict[str, list[LinhaDia]] = defaultdict(list)
    for linha in dados.dias:
        if linha.data >= inicio:
            por_anuncio[linha.anuncio_id].append(linha)
    ticket = ticket_medio(dados) if regras.metrica_principal == "roas" else None
    gastou = agregar(dados.dias, *janela(dados.hoje, DIAS_MEMORIA), Tipo.ANUNCIO)
    out = {}
    for anuncio_id in sorted(por_anuncio):
        obj = dados.objeto(anuncio_id)
        if obj is not None and obj.arquivado:
            continue
        if anuncio_id not in gastou or gastou[anuncio_id].gasto <= 0:
            continue
        out[anuncio_id] = classificar_anuncio(
            anuncio_id, por_anuncio[anuncio_id], regras, dados.hoje, ticket
        )
    return out
