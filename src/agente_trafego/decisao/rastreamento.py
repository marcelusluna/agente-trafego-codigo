"""Checagens de rastreamento (ARQUITETURA.md, seção 8.9), usadas pelo Grafo de Auditoria.

Cada checagem devolve `Achado`s com gravidade e evidência. Checagem cujo dado ainda não
existe (deduplicação, qualidade de correspondência, vendas informadas, leads) devolve um
achado `sem_dados` em vez de calar ou de alarmar à toa.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from agente_trafego.decisao.metricas import agregar, janela, por_dia
from agente_trafego.decisao.tipos import Achado, DadosConta, Gravidade, Tipo

# Tipo do evento do objeto promovido (Meta) -> nome do evento padrão do pixel.
EVENTO_PIXEL = {
    "PURCHASE": "Purchase",
    "LEAD": "Lead",
    "COMPLETE_REGISTRATION": "CompleteRegistration",
    "CONTACT": "Contact",
    "ADD_TO_CART": "AddToCart",
    "INITIATED_CHECKOUT": "InitiateCheckout",
    "VIEW_CONTENT": "ViewContent",
    "SCHEDULE": "Schedule",
    "SUBMIT_APPLICATION": "SubmitApplication",
    "SEARCH": "Search",
    "ADD_PAYMENT_INFO": "AddPaymentInfo",
    "SUBSCRIBE": "Subscribe",
    "START_TRIAL": "StartTrial",
}

# Categoria de negócio de cada objetivo de otimização e de cada evento de conversão.
TOPO = {"LINK_CLICKS", "LANDING_PAGE_VIEWS", "IMPRESSIONS", "REACH", "POST_ENGAGEMENT",
        "PROFILE_VISIT", "VISIT_INSTAGRAM_PROFILE", "THRUPLAY", "VIDEO_VIEWS", "PAGE_LIKES",
        "AD_RECALL_LIFT", "ENGAGED_USERS"}  # fmt: skip
CATEGORIA_OTIMIZACAO = {
    "CONVERSATIONS": "mensagem",
    "REPLIES": "mensagem",
    "LEAD_GENERATION": "lead",
    "QUALITY_LEAD": "lead",
    "VALUE": "compra",
}
CATEGORIA_EVENTO_PIXEL = {"PURCHASE": "compra", "LEAD": "lead", "COMPLETE_REGISTRATION": "lead",
                          "SUBMIT_APPLICATION": "lead", "CONTACT": "mensagem",
                          "SCHEDULE": "lead"}  # fmt: skip


def categoria_conversao(evento: str | None) -> str | None:
    if not evento:
        return None
    e = evento.lower()
    if "messaging" in e or "conversation" in e:
        return "mensagem"
    if "purchase" in e:
        return "compra"
    if "lead" in e or "registration" in e:
        return "lead"
    return None


def categoria_otimizacao(otimizacao: str | None, evento_pixel: str | None) -> str | None:
    if not otimizacao:
        return None
    if otimizacao in TOPO:
        return "topo"
    if otimizacao == "OFFSITE_CONVERSIONS":
        return CATEGORIA_EVENTO_PIXEL.get(evento_pixel or "")
    return CATEGORIA_OTIMIZACAO.get(otimizacao)


@dataclass(frozen=True)
class LimitesRastreamento:
    qualidade_minima: Decimal = Decimal("6.0")
    queda_brusca: float = 0.5  # eventos dos últimos 3 dias abaixo de 50% da média de 28
    queda_equivalente: float = 0.7  # ...sem cliques caindo abaixo de 70% da média
    divergencia_vendas: float = 0.3
    taxa_lead_suspeito: float = 0.3


@dataclass(frozen=True)
class DadosExternos:
    """Dados que chegam em etapas seguintes. None = ainda não há."""

    deduplicacao_ok: bool | None = None
    conversoes_informadas: Decimal | None = None
    taxa_lead_suspeito: float | None = None


def _conjuntos_ativos_com_gasto(dados: DadosConta) -> list:
    gasto = agregar(dados.dias, *janela(dados.hoje, 7), Tipo.CONJUNTO)
    return [
        o for o in dados.objetos
        if o.tipo == Tipo.CONJUNTO and o.ativo and gasto.get(o.id) and gasto[o.id].gasto > 0
    ]  # fmt: skip


def checar(
    dados: DadosConta,
    limites: LimitesRastreamento | None = None,
    externos: DadosExternos | None = None,
) -> list[Achado]:
    lim = limites or LimitesRastreamento()
    ext = externos or DadosExternos()
    achados: list[Achado] = []
    conjuntos = _conjuntos_ativos_com_gasto(dados)
    i7, f7 = janela(dados.hoje, 7)
    i28, f28 = janela(dados.hoje, 28)
    eventos_7d: dict[str, int] = defaultdict(int)
    for s in dados.sinais:
        if s.origem == "todas" and i7 <= s.data <= f7:
            eventos_7d[s.evento] += s.quantidade

    # 1. Otimizando para evento do pixel que não disparou em 7 dias.
    for c in conjuntos:
        if c.evento_otimizacao != "OFFSITE_CONVERSIONS" or not c.evento_pixel_otimizado:
            continue
        nome = EVENTO_PIXEL.get(c.evento_pixel_otimizado, c.evento_pixel_otimizado)
        if eventos_7d.get(nome, 0) == 0:
            achados.append(Achado("evento_otimizado_sem_disparo", Gravidade.CRITICO,
                                  f"conjunto otimiza para {nome}, que não disparou em 7 dias",
                                  (c.id,), {"evento": nome}))  # fmt: skip

    # 2. Evento de otimização diferente da conversão principal (topo de funil fica para 8.10).
    principal = categoria_conversao(dados.evento_conversao)
    if principal:
        for c in conjuntos:
            cat = categoria_otimizacao(c.evento_otimizacao, c.evento_pixel_otimizado)
            if cat and cat not in ("topo", principal):
                achados.append(Achado("otimizacao_diferente_da_conversao", Gravidade.CRITICO,
                                      f"conjunto otimiza para {cat}, mas a conta mede {principal}",
                                      (c.id,), {"otimizacao": c.evento_otimizacao,
                                                "evento_pixel": c.evento_pixel_otimizado,
                                                "conversao": dados.evento_conversao}))  # fmt: skip

    origens = {s.origem for s in dados.sinais if i28 <= s.data <= f28 and s.quantidade > 0}
    pixels = {s.pixel_id for s in dados.sinais if i28 <= s.data <= f28 and s.quantidade > 0}
    # 3. Só navegador, sem API de Conversões.
    if "navegador" in origens and "servidor" not in origens:
        achados.append(Achado("sem_api_de_conversoes", Gravidade.IMPORTANTE,
                              "eventos só do navegador: falta a API de Conversões",
                              tuple(sorted(pixels))))  # fmt: skip

    # 4. Deduplicação navegador x servidor.
    if "navegador" in origens and "servidor" in origens:
        if ext.deduplicacao_ok is None:
            achados.append(Achado("deduplicacao", Gravidade.SEM_DADOS,
                                  "não foi possível conferir a deduplicação (event_id)"))  # fmt: skip
        elif not ext.deduplicacao_ok:
            achados.append(Achado("deduplicacao", Gravidade.CRITICO,
                                  "eventos do navegador e da API sem deduplicação"))  # fmt: skip

    # 5. Qualidade de correspondência.
    notas = [s.qualidade_correspondencia for s in dados.sinais
             if s.qualidade_correspondencia is not None and i7 <= s.data <= f7]  # fmt: skip
    if pixels and not notas:
        achados.append(Achado("qualidade_correspondencia", Gravidade.SEM_DADOS,
                              "a Meta não informou a qualidade de correspondência"))  # fmt: skip
    elif notas and min(notas) < lim.qualidade_minima:
        achados.append(Achado("qualidade_correspondencia", Gravidade.IMPORTANTE,
                              "qualidade de correspondência dos eventos abaixo do limite",
                              evidencia={"menor": min(notas), "limite": lim.qualidade_minima}))  # fmt: skip

    # 6. Queda brusca de eventos sem queda de cliques.
    achados += _queda_brusca(dados, lim)

    # 7. Conversões da Meta x informadas.
    if ext.conversoes_informadas is not None:
        meta = agregar(dados.dias, i7, f7).get("conta")
        conv_meta = meta.conversoes if meta else Decimal(0)
        base = max(ext.conversoes_informadas, Decimal(1))
        if abs(conv_meta - ext.conversoes_informadas) / base > Decimal(str(lim.divergencia_vendas)):
            achados.append(Achado("conversoes_divergentes", Gravidade.IMPORTANTE,
                                  "conversões na Meta muito diferentes das informadas",
                                  evidencia={"meta": conv_meta,
                                             "informadas": ext.conversoes_informadas}))  # fmt: skip

    # 8. Leads suspeitos.
    if ext.taxa_lead_suspeito is not None and ext.taxa_lead_suspeito > lim.taxa_lead_suspeito:
        achados.append(Achado("leads_suspeitos", Gravidade.IMPORTANTE,
                              "taxa de leads suspeitos acima do limite",
                              evidencia={"taxa": ext.taxa_lead_suspeito}))  # fmt: skip
    return achados


def _queda_brusca(dados: DadosConta, lim: LimitesRastreamento) -> list[Achado]:
    i28, f28 = janela(dados.hoje, 28)
    i3 = f28 - timedelta(days=2)
    por_data: dict = defaultdict(int)
    for s in dados.sinais:
        if s.origem == "todas" and i28 <= s.data <= f28:
            por_data[s.data] += s.quantidade
    media_28 = sum(por_data.values()) / 28
    if media_28 < 1:
        return []
    media_3 = sum(v for d, v in por_data.items() if d >= i3) / 3
    cliques = por_dia(dados.dias, i28, f28)
    cliques_28 = sum(t.cliques for t in cliques.values()) / 28
    cliques_3 = sum(t.cliques for d, t in cliques.items() if d >= i3) / 3
    if media_3 < media_28 * lim.queda_brusca and (
        cliques_28 == 0 or cliques_3 >= cliques_28 * lim.queda_equivalente
    ):
        return [Achado("queda_brusca_de_eventos", Gravidade.CRITICO,
                       "eventos do pixel despencaram sem queda equivalente de cliques",
                       evidencia={"media_3d": media_3, "media_28d": media_28,
                                  "cliques_3d": cliques_3, "cliques_28d": cliques_28})]  # fmt: skip
    return []
