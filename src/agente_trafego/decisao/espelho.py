"""Espelho da BM: os números da conta como o Gerenciador de Anúncios mostra.

Sem meta, sem julgamento e sem estimativa. É o que a IA mostra ao gestor antes de
qualquer análise; interpretar é trabalho dele, e a análise só entra quando ele define
as metas da conta (seção 8.2).

"Resultado" segue a regra do Gerenciador: é a ação do objetivo de otimização de cada
conjunto (conversa iniciada, lead, compra do pixel, clique no link etc.). Uma campanha
cujos conjuntos otimizam para resultados diferentes não tem resultado único, e o espelho
mostra isso em vez de somar coisas diferentes. Alcance e frequência ficam de fora: a
coleta guarda o alcance por dia, e somar dias não dá o alcance do período.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from agente_trafego.decisao.tipos import DadosConta, Objeto, Tipo

ZERO = Decimal(0)
CONVERSA = "onsite_conversion.messaging_conversation_started_7d"

# Objetivo de otimização do conjunto -> (ação da Meta, nome do resultado).
RESULTADO_POR_OTIMIZACAO: dict[str, tuple[str, str]] = {
    "CONVERSATIONS": (CONVERSA, "conversas iniciadas"),
    "REPLIES": (CONVERSA, "conversas iniciadas"),
    "LEAD_GENERATION": ("lead", "leads"),
    "QUALITY_LEAD": ("lead", "leads"),
    "LINK_CLICKS": ("link_click", "cliques no link"),
    "LANDING_PAGE_VIEWS": ("landing_page_view", "visualizações da página de destino"),
    "POST_ENGAGEMENT": ("post_engagement", "engajamentos com a publicação"),
    "VALUE": ("omni_purchase", "compras"),
    "IMPRESSIONS": ("impressoes", "impressões"),
}

NOME_EVENTO_PIXEL = {
    "PURCHASE": "compras",
    "LEAD": "leads no site",
    "COMPLETE_REGISTRATION": "cadastros",
    "ADD_TO_CART": "adições ao carrinho",
    "INITIATED_CHECKOUT": "finalizações de compra iniciadas",
    "VIEW_CONTENT": "visualizações de conteúdo",
    "CONTACT": "contatos",
    "SCHEDULE": "agendamentos",
}


def resultado_do_conjunto(conjunto: Objeto | None) -> tuple[str, str] | None:
    """(ação, nome) do resultado de um conjunto, ou None quando a Meta não o informa na coleta
    (ex.: visitas ao perfil, alcance)."""
    if conjunto is None or not conjunto.evento_otimizacao:
        return None
    if conjunto.evento_otimizacao == "OFFSITE_CONVERSIONS":
        evento = conjunto.evento_pixel_otimizado
        if not evento:
            return None
        return (f"offsite_conversion.fb_pixel_{evento.lower()}",
                NOME_EVENTO_PIXEL.get(evento, f"eventos {evento.lower()} do pixel"))  # fmt: skip
    return RESULTADO_POR_OTIMIZACAO.get(conjunto.evento_otimizacao)


@dataclass
class LinhaEspelho:
    objeto: Objeto
    nivel: int  # 0 campanha, 1 conjunto, 2 anúncio
    gasto: Decimal = ZERO
    impressoes: int = 0
    cliques: int = 0
    cliques_link: int = 0
    resultado: str | None = None  # nome do resultado; "vários" quando não é único
    resultados: Decimal | None = None

    @property
    def custo_por_resultado(self) -> Decimal | None:
        if not self.resultados:
            return None
        return self.gasto / self.resultados

    @property
    def ctr(self) -> float | None:
        return self.cliques / self.impressoes if self.impressoes else None

    @property
    def cpm(self) -> Decimal | None:
        return self.gasto / self.impressoes * 1000 if self.impressoes else None


def _conjunto_de(dados: DadosConta, o: Objeto) -> Objeto | None:
    return dados.objeto(o.pai_id) if o.tipo == Tipo.ANUNCIO and o.pai_id else o


def espelho(dados: DadosConta, inicio: date, fim: date) -> list[LinhaEspelho]:
    """Campanhas, conjuntos e anúncios que estão ativos ou gastaram no período, em árvore
    (campanha, seus conjuntos, os anúncios de cada um), ordenados por gasto."""
    por_anuncio: dict[str, list] = defaultdict(list)
    for d in dados.dias:
        if inicio <= d.data <= fim:
            por_anuncio[d.anuncio_id].append(d)

    linhas: dict[str, LinhaEspelho] = {}
    nivel = {Tipo.CAMPANHA: 0, Tipo.CONJUNTO: 1, Tipo.ANUNCIO: 2}
    for o in dados.objetos:
        linhas[o.id] = LinhaEspelho(o, nivel[o.tipo])

    for anuncio_id, dias in por_anuncio.items():
        anuncio = dados.objeto(anuncio_id)
        conjunto_id = dias[0].conjunto_id
        campanha_id = dias[0].campanha_id
        res = resultado_do_conjunto(dados.objeto(conjunto_id) if conjunto_id else None)
        alvo_ids = [i for i in (anuncio_id if anuncio else None, conjunto_id, campanha_id) if i]
        for d in dias:
            qtd = None
            if res:
                acao, _ = res
                qtd = Decimal(d.impressoes) if acao == "impressoes" else d.acoes.get(acao, ZERO)
            for oid in alvo_ids:
                linha = linhas.get(oid)
                if linha is None:
                    continue
                linha.gasto += d.gasto
                linha.impressoes += d.impressoes
                linha.cliques += d.cliques
                linha.cliques_link += d.cliques_link
                _somar_resultado(linha, res[1] if res else None, qtd)

    def entra(linha: LinhaEspelho) -> bool:
        return linha.gasto > 0 or (linha.objeto.ativo and not linha.objeto.arquivado)

    def filhos(pai_id: str | None, tipo: Tipo) -> list[LinhaEspelho]:
        itens = [linhas[o.id] for o in dados.objetos
                 if o.tipo == tipo and o.pai_id == pai_id and entra(linhas[o.id])]  # fmt: skip
        return sorted(itens, key=lambda x: (-x.gasto, x.objeto.id))

    saida: list[LinhaEspelho] = []
    for c in filhos(None, Tipo.CAMPANHA):
        saida.append(c)
        for s in filhos(c.objeto.id, Tipo.CONJUNTO):
            saida.append(s)
            saida.extend(filhos(s.objeto.id, Tipo.ANUNCIO))
    return saida


def _somar_resultado(linha: LinhaEspelho, nome: str | None, qtd: Decimal | None) -> None:
    if linha.resultado == "vários":
        return
    if linha.resultado is None and linha.resultados is None:
        linha.resultado, linha.resultados = nome, qtd
        return
    if nome != linha.resultado:
        linha.resultado, linha.resultados = "vários", None
        return
    if qtd is not None:
        linha.resultados = (linha.resultados or ZERO) + qtd


def totais_por_resultado(linhas: list[LinhaEspelho]) -> dict[str, tuple[Decimal, Decimal]]:
    """Total da conta por tipo de resultado: {nome: (resultados, gasto dos conjuntos)}."""
    total: dict[str, list[Decimal]] = {}
    for linha in linhas:
        if linha.nivel != 1 or linha.resultado in (None, "vários"):
            continue
        t = total.setdefault(linha.resultado, [ZERO, ZERO])
        t[0] += linha.resultados or ZERO
        t[1] += linha.gasto
    return {k: (v[0], v[1]) for k, v in sorted(total.items())}
