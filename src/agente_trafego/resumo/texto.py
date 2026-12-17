"""Textos do resumo da manhã: as mensagens dos itens e a linha do resultado do que o
gestor fez pela IA nos dias anteriores. Funções puras."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from agente_trafego.decisao.metricas import Totais, agregar
from agente_trafego.decisao.tipos import DadosConta, Tipo
from agente_trafego.escrita.analise import rotulo
from agente_trafego.grafos.comando.estado import Botao
from agente_trafego.grafos.comando.numeros import reais

NOME_TIPO = {"anuncio": "anúncio", "conjunto": "conjunto", "campanha": "campanha"}
DIAS_MINIMOS_DEPOIS = 2


def botoes_do_item(i: int, item: dict[str, Any]) -> list[Botao]:
    from agente_trafego.resumo.acompanhamento import ESCADAS  # evita import circular

    if item.get("botoes") is not None:
        return [Botao(b[0], b[1]) for b in item["botoes"]]
    botoes = []
    if item.get("acao") and item["acao"].get("acao") == "pausar":
        botoes.append(Botao(f"resumo:pausar:{i}", "Pausar"))
    escada = ESCADAS.get(item.get("tipo", ""))
    if not escada:
        botoes.append(Botao(f"resumo:visto:{i}", "Já estou vendo"))
        return botoes
    botoes.append(Botao(f"resumo:visto:{i}", "Vou resolver"))
    if len(escada) > 1:
        botoes.append(Botao(f"resumo:outra:{i}", "Outra opção"))
    return botoes


def mensagens(
    primeiro: str, itens: list[dict[str, Any]], n_contas: int, resultado: str | None
) -> list[tuple[str, list[Botao]]]:
    """Até 3 mensagens: uma por item, cada uma com os seus botões. Sem itens, uma só."""
    if not itens:
        contas = "Sua conta ativa está" if n_contas == 1 else f"Suas {n_contas} contas ativas estão"
        texto = f"Bom dia, {primeiro}. {contas} dentro do normal hoje."
        return [(f"{texto}\n\n{resultado}" if resultado else texto, [])]
    pontos = "1 ponto pede" if len(itens) == 1 else f"{len(itens)} pontos pedem"
    saida = []
    for i, item in enumerate(itens):
        texto = item["texto"]
        if i == 0:
            texto = f"Bom dia, {primeiro}. {pontos} atenção hoje.\n\n{texto}"
        if i == len(itens) - 1 and resultado:
            texto = f"{texto}\n\n{resultado}"
        saida.append((texto, botoes_do_item(i, item)))
    return saida


def _cpa(t: Totais | None) -> Decimal | None:
    return t.gasto / t.conversoes if t and t.conversoes else None


def resultado_da_acao(dados: DadosConta, acao: dict[str, Any], quando: date) -> str | None:
    """O que aconteceu depois de uma pausa ou mudança de verba feita pela IA."""
    fim_depois = dados.hoje - timedelta(days=1)
    dias_depois = (fim_depois - quando).days + 1
    if dias_depois < DIAS_MINIMOS_DEPOIS:
        return None
    ini_antes, fim_antes = quando - timedelta(days=7), quando - timedelta(days=1)
    evento = dados.evento_conversao
    dia = quando.strftime("%d/%m")
    conta_antes = agregar(dados.dias, ini_antes, fim_antes).get("conta")
    conta_depois = agregar(dados.dias, quando, fim_depois).get("conta")
    a, d = _cpa(conta_antes), _cpa(conta_depois)
    if acao.get("acao") == "pausar":
        o = acao["objeto"]
        nivel = Tipo(o["tipo"])
        t = agregar(dados.dias, ini_antes, fim_antes, nivel).get(o["id"])
        if not t or not t.gasto:
            return None
        texto = (f'Do que você fez: o {NOME_TIPO[o["tipo"]]} "{o["nome"]}", pausado em {dia}, '
                 f"gastava {reais(t.gasto / 7)} por dia")  # fmt: skip
        if a and d:
            texto += f"; desde então o custo por {rotulo(evento)} da conta foi de {reais(a)} para {reais(d)}"
        return texto + "."
    if acao.get("acao") == "orcamento" and acao.get("alvo"):
        o = acao["alvo"]
        nivel = Tipo(o["tipo"])
        antes = agregar(dados.dias, ini_antes, fim_antes, nivel).get(o["id"])
        depois = agregar(dados.dias, quando, fim_depois, nivel).get(o["id"])
        if not antes or not depois or not antes.conversoes:
            return None
        ca, cd = _cpa(antes), _cpa(depois)
        texto = (f'Do que você fez: desde a mudança de verba do {NOME_TIPO[o["tipo"]]} '
                 f'"{o["nome"]}" em {dia}, ele foi de {antes.conversoes / 7:.1f} para '
                 f"{depois.conversoes / dias_depois:.1f} {rotulo(evento, plural=True)} por dia")  # fmt: skip
        if ca and cd:
            texto += f", com custo de {reais(ca)} para {reais(cd)}"
        return texto + "."
    return None
