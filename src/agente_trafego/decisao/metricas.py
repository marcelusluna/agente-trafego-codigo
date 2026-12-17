"""Métricas calculadas (ARQUITETURA.md, seção 8.1).

Soma os dias de cada objeto numa janela e calcula as taxas. Uma janela de N dias
termina ontem (o dia de hoje está incompleto). Taxas sem denominador são `None`, nunca
zero: "sem clique" é diferente de "CTR zero".

Limite conhecido: o alcance da Meta não soma entre dias (a mesma pessoa conta em cada
dia), então a frequência da janela é estimada pela soma dos alcances diários e fica
abaixo da real. A regra de fadiga usa o limite já pensando nisso.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from scipy.stats import linregress

from agente_trafego.decisao.tipos import ZERO, LinhaDia, Tipo

JANELAS = (3, 7, 14)

# Ações da Meta para cada etapa do funil, na ordem. A primeira presente vale.
ETAPAS_FUNIL: dict[str, tuple[str, ...]] = {
    "clique_link": ("link_click",),
    "chegada": ("landing_page_view", "omni_landing_page_view"),
    "visualizacao": ("omni_view_content", "offsite_conversion.fb_pixel_view_content",
                     "view_content"),
    "carrinho": ("omni_add_to_cart", "offsite_conversion.fb_pixel_add_to_cart", "add_to_cart"),
    "checkout": ("omni_initiated_checkout", "offsite_conversion.fb_pixel_initiate_checkout",
                 "initiate_checkout"),
    "compra": ("omni_purchase", "offsite_conversion.fb_pixel_purchase", "purchase"),
    "lead": ("lead", "onsite_conversion.lead_grouped", "offsite_conversion.fb_pixel_lead"),
    "conversa": ("onsite_conversion.messaging_conversation_started_7d",),
}  # fmt: skip
PASSAGENS = (
    ("chegada", "clique_link"),
    ("visualizacao", "chegada"),
    ("carrinho", "visualizacao"),
    ("checkout", "carrinho"),
    ("compra", "checkout"),
    ("lead", "chegada"),
)


def janela(hoje: date, dias: int, deslocamento: int = 0) -> tuple[date, date]:
    """Intervalo de `dias` dias completos terminando `deslocamento` dias antes de ontem."""
    fim = hoje - timedelta(days=1 + deslocamento)
    return fim - timedelta(days=dias - 1), fim


def _div(a, b) -> float | None:
    return float(a) / float(b) if b else None


@dataclass
class Totais:
    gasto: Decimal = ZERO
    impressoes: int = 0
    alcance: int = 0
    cliques: int = 0
    cliques_link: int = 0
    conversoes: Decimal = ZERO
    receita: Decimal = ZERO
    acoes: dict[str, Decimal] = field(default_factory=dict)

    def somar(self, linha: LinhaDia) -> None:
        self.gasto += linha.gasto
        self.impressoes += linha.impressoes
        self.alcance += linha.alcance
        self.cliques += linha.cliques
        self.cliques_link += linha.cliques_link
        self.conversoes += linha.conversoes
        self.receita += linha.receita
        for k, v in linha.acoes.items():
            self.acoes[k] = self.acoes.get(k, ZERO) + v

    @property
    def ctr(self) -> float | None:
        return _div(self.cliques, self.impressoes)

    @property
    def cpm(self) -> float | None:
        r = _div(self.gasto, self.impressoes)
        return None if r is None else r * 1000

    @property
    def cpc(self) -> float | None:
        return _div(self.gasto, self.cliques)

    @property
    def cpa(self) -> float | None:
        return _div(self.gasto, self.conversoes)

    @property
    def roas(self) -> float | None:
        return _div(self.receita, self.gasto)

    @property
    def frequencia(self) -> float | None:
        return _div(self.impressoes, self.alcance)

    @property
    def taxa_conversao(self) -> float | None:
        return _div(self.conversoes, self.cliques)

    def etapa(self, nome: str) -> Decimal | None:
        """Quantidade de uma etapa do funil, ou None se a Meta não registrou a ação."""
        if nome == "clique_link" and self.cliques_link:
            return Decimal(self.cliques_link)
        for acao in ETAPAS_FUNIL[nome]:
            if acao in self.acoes:
                return self.acoes[acao]
        return None


def chave(linha: LinhaDia, nivel: Tipo) -> str:
    return {
        Tipo.ANUNCIO: linha.anuncio_id,
        Tipo.CONJUNTO: linha.conjunto_id,
        Tipo.CAMPANHA: linha.campanha_id,
    }[nivel]


def agregar(
    linhas: Iterable[LinhaDia], inicio: date, fim: date, nivel: Tipo | None = None
) -> dict[str, Totais]:
    """Totais por objeto do nível pedido (ou da conta inteira, chave "conta")."""
    out: dict[str, Totais] = defaultdict(Totais)
    for linha in linhas:
        if inicio <= linha.data <= fim:
            out["conta" if nivel is None else chave(linha, nivel)].somar(linha)
    return dict(out)


def por_dia(linhas: Iterable[LinhaDia], inicio: date, fim: date) -> dict[date, Totais]:
    out: dict[date, Totais] = {}
    for linha in linhas:
        if inicio <= linha.data <= fim:
            out.setdefault(linha.data, Totais()).somar(linha)
    return out


def tendencia_ctr(linhas: Iterable[LinhaDia], hoje: date, dias: int = 7) -> float | None:
    """Inclinação da regressão do CTR diário na janela, dividida pelo CTR médio.

    -0,05 quer dizer: o CTR cai cerca de 5% da média por dia. None com menos de 3 dias
    com impressão ou CTR médio zero.
    """
    inicio, fim = janela(hoje, dias)
    serie = sorted((d, t.ctr) for d, t in por_dia(linhas, inicio, fim).items() if t.impressoes)
    if len(serie) < 3:
        return None
    x = [(d - inicio).days for d, _ in serie]
    y = [c or 0.0 for _, c in serie]
    media = sum(y) / len(y)
    if media == 0 or len(set(y)) == 1:
        return 0.0 if media else None
    return float(linregress(x, y).slope) / media


@dataclass(frozen=True)
class Funil:
    quantidades: Mapping[str, Decimal]
    taxas: Mapping[str, float]  # "chegada/clique_link" -> 0.72
    custos: Mapping[str, float]  # custo por etapa


def funil(t: Totais) -> Funil:
    """Etapas do funil presentes, taxa de cada passagem e custo por etapa (8.1)."""
    qtd = {e: q for e in ETAPAS_FUNIL if (q := t.etapa(e)) is not None and q > 0}
    taxas = {
        f"{depois}/{antes}": float(qtd[depois] / qtd[antes])
        for depois, antes in PASSAGENS
        if depois in qtd and antes in qtd
    }
    custos = {e: float(t.gasto / q) for e, q in qtd.items()}
    return Funil(quantidades=qtd, taxas=taxas, custos=custos)


def comparar_por_destino(
    totais: Mapping[str, Totais], destinos: Mapping[str, str | None]
) -> dict[str, dict[str, float | None]]:
    """Taxa de chegada e de conversão por URL de destino, somando os anúncios que levam
    à mesma página. Se todos os anúncios de uma página convertem mal depois do clique, o
    problema tende a ser a página, não o criativo (8.1, item 4)."""
    por_url: dict[str, Totais] = defaultdict(Totais)
    for anuncio, t in totais.items():
        url = destinos.get(anuncio)
        if url:
            alvo = por_url[url]
            for campo in ("gasto", "impressoes", "alcance", "cliques", "cliques_link",
                          "conversoes", "receita"):  # fmt: skip
                setattr(alvo, campo, getattr(alvo, campo) + getattr(t, campo))
            for k, v in t.acoes.items():
                alvo.acoes[k] = alvo.acoes.get(k, ZERO) + v
    return {
        url: {
            "ctr": t.ctr,
            "taxa_chegada": funil(t).taxas.get("chegada/clique_link"),
            "taxa_conversao": t.taxa_conversao,
        }
        for url, t in por_url.items()
    }
