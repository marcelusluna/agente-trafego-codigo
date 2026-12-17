"""Checagens de estrutura (ARQUITETURA.md, seção 8.10): boas práticas de um sênior.

1. Verba do conjunto insuficiente para sair do aprendizado (~50 conversões por semana).
2. Fragmentação: muitos conjuntos dividindo pouca verba.
3. Provável sobreposição de públicos entre conjuntos ativos. A Meta não informa a
   sobreposição real; comparamos a segmentação (local, idade, gênero, interesses,
   públicos personalizados) e marcamos pares muito parecidos como "provável".
4. Anúncios demais ou de menos no conjunto para a verba.
5. Alterações significativas repetidas no mesmo objeto em aprendizado.
6. Conjunto otimizando para topo de funil numa campanha de conversão.

Os números de referência ficam em `LimitesEstrutura` (a base de conhecimento poderá
ajustá-los por organização).
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from itertools import combinations
from typing import Any

from agente_trafego.decisao.acoes import portador_da_verba
from agente_trafego.decisao.metricas import agregar, janela
from agente_trafego.decisao.rastreamento import TOPO
from agente_trafego.decisao.tipos import Achado, DadosConta, Gravidade, Objeto, Tipo

ALTERACOES_SIGNIFICATIVAS = {
    "update_ad_set_budget", "update_campaign_budget", "update_ad_set_target_spec",
    "update_ad_set_optimization_goal", "update_ad_set_bid_strategy", "update_ad_creative",
    "update_ad_set_bid_amount", "create_ad",
}  # fmt: skip
OBJETIVOS_CONVERSAO = {"OUTCOME_SALES", "OUTCOME_LEADS", "CONVERSIONS", "LEAD_GENERATION",
                       "MESSAGES", "PRODUCT_CATALOG_SALES", "OUTCOME_APP_PROMOTION"}  # fmt: skip


@dataclass(frozen=True)
class LimitesEstrutura:
    conversoes_semana_aprendizado: int = 50
    conjuntos_para_fragmentar: int = 4
    similaridade_sobreposicao: float = 0.8
    anuncios_min: int = 2
    anuncios_max: int = 6
    verba_dia_por_anuncio_em_cpas: Decimal = Decimal("0.5")
    alteracoes_repetidas: int = 2


def _verba_diaria(dados: DadosConta, conjunto: Objeto, irmaos_ativos: int) -> Decimal | None:
    portador = portador_da_verba(dados, conjunto.id)
    if portador is None or portador.orcamento is None:
        return None
    if portador.tipo == Tipo.CAMPANHA:
        return portador.orcamento / max(irmaos_ativos, 1)
    return portador.orcamento


def _tokens(publico: dict[str, Any]) -> set[str]:
    """Traços da segmentação usados para comparar públicos."""
    t: set[str] = set()
    geo = publico.get("geo_locations") or {}
    for c in geo.get("countries", []):
        t.add(f"pais:{c}")
    for tipo in ("regions", "cities", "zips", "custom_locations", "places"):
        for item in geo.get(tipo, []):
            t.add(f"{tipo}:{item.get('key') or item.get('name') or item}")
    idade_min, idade_max = publico.get("age_min", 18), publico.get("age_max", 65)
    for faixa in range(idade_min // 5, idade_max // 5 + 1):
        t.add(f"idade:{faixa}")
    for g in publico.get("genders", [1, 2]):
        t.add(f"genero:{g}")
    for grupo in publico.get("flexible_spec", []):
        for chave, itens in grupo.items():
            for i in itens:
                t.add(f"{chave}:{i.get('id') if isinstance(i, dict) else i}")
    for chave in ("interests", "behaviors", "custom_audiences"):
        for i in publico.get(chave, []):
            t.add(f"{chave}:{i.get('id') if isinstance(i, dict) else i}")
    return t


def similaridade(a: dict[str, Any], b: dict[str, Any]) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def checar(
    dados: DadosConta,
    alvo_cpa: Decimal | None,
    limites: LimitesEstrutura | None = None,
    topo_justificado: bool = False,
) -> list[Achado]:
    """`alvo_cpa` (ou o CPA observado, para contas por ROAS) dá a escala de verba."""
    lim = limites or LimitesEstrutura()
    achados: list[Achado] = []
    conjuntos = [o for o in dados.objetos if o.tipo == Tipo.CONJUNTO and o.ativo]
    por_campanha: dict[str | None, list[Objeto]] = defaultdict(list)
    for c in conjuntos:
        por_campanha[c.pai_id].append(c)
    anuncios_ativos: dict[str, int] = defaultdict(int)
    for o in dados.objetos:
        if o.tipo == Tipo.ANUNCIO and o.ativo and o.pai_id:
            anuncios_ativos[o.pai_id] += 1

    if alvo_cpa is None:
        t = agregar(dados.dias, *janela(dados.hoje, 30)).get("conta")
        alvo_cpa = (t.gasto / t.conversoes) if t and t.conversoes else None

    insuficientes = []
    for c in conjuntos:
        verba = _verba_diaria(dados, c, len(por_campanha[c.pai_id]))
        # 1. Verba para aprender.
        if verba is not None and alvo_cpa:
            conv_semana = verba * 7 / alvo_cpa
            if conv_semana < lim.conversoes_semana_aprendizado:
                insuficientes.append(c.id)
                achados.append(Achado("verba_insuficiente_para_aprender", Gravidade.IMPORTANTE,
                                      f"verba dá para ~{conv_semana:.0f} conversões por semana "
                                      f"(referência: {lim.conversoes_semana_aprendizado})",
                                      (c.id,), {"verba_diaria": verba, "cpa_referencia": alvo_cpa}))  # fmt: skip
        # 4. Anúncios por conjunto.
        n = anuncios_ativos.get(c.id, 0)
        if n < lim.anuncios_min:
            achados.append(Achado("poucos_anuncios", Gravidade.IMPORTANTE,
                                  f"conjunto com {n} anúncio(s) ativo(s): sem teste de criativo",
                                  (c.id,)))  # fmt: skip
        elif (
            verba is not None
            and alvo_cpa
            and (n > lim.anuncios_max or verba / n < alvo_cpa * lim.verba_dia_por_anuncio_em_cpas)
        ):
            achados.append(Achado("anuncios_demais", Gravidade.IMPORTANTE,
                                  f"{n} anúncios dividindo R$ {verba:.2f} por dia",
                                  (c.id,), {"anuncios": n, "verba_diaria": verba}))  # fmt: skip

    # 2. Fragmentação.
    if len(conjuntos) >= lim.conjuntos_para_fragmentar and len(insuficientes) * 2 > len(conjuntos):
        achados.append(Achado("fragmentacao", Gravidade.IMPORTANTE,
                              f"{len(conjuntos)} conjuntos ativos, {len(insuficientes)} sem verba "
                              "para aprender: considere juntar", tuple(insuficientes)))  # fmt: skip

    # 3. Sobreposição provável.
    for a, b in combinations(sorted(conjuntos, key=lambda o: o.id), 2):
        sim = similaridade(dict(a.publico), dict(b.publico))
        if sim >= lim.similaridade_sobreposicao:
            achados.append(Achado("provavel_sobreposicao", Gravidade.IMPORTANTE,
                                  f"segmentações {sim:.0%} parecidas: provável sobreposição",
                                  (a.id, b.id), {"similaridade": round(sim, 3)}))  # fmt: skip

    # 5. Alterações repetidas em aprendizado.
    desde = dados.agora - timedelta(days=7)
    contagem: dict[str, int] = defaultdict(int)
    for alt in dados.alteracoes:
        if alt.objeto_id and alt.tipo in ALTERACOES_SIGNIFICATIVAS and alt.ocorrida_em >= desde:
            contagem[alt.objeto_id] += 1
    for oid, n in sorted(contagem.items()):
        obj = dados.objeto(oid)
        if obj and obj.em_aprendizado and n >= lim.alteracoes_repetidas:
            achados.append(Achado("alteracoes_em_aprendizado", Gravidade.IMPORTANTE,
                                  f"{n} alterações significativas em 7 dias durante o aprendizado",
                                  (oid,), {"alteracoes": n}))  # fmt: skip

    # 6. Topo de funil em campanha de conversão.
    if not topo_justificado:
        for c in conjuntos:
            campanha = dados.objeto(c.pai_id) if c.pai_id else None
            if (campanha and campanha.objetivo in OBJETIVOS_CONVERSAO
                    and c.evento_otimizacao in TOPO):  # fmt: skip
                achados.append(Achado("topo_em_campanha_de_conversao", Gravidade.IMPORTANTE,
                                      f"campanha de conversão com conjunto otimizando "
                                      f"{c.evento_otimizacao}", (c.id,)))  # fmt: skip
    return achados
