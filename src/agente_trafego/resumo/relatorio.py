"""Relatório diário: os números de ontem de uma conta, prontos para o gestor encaminhar.

O gestor liga por conta ("liga o relatório diário da conta X"). Ele chega de manhã, junto
com o resumo, com o dia de ontem já fechado na Meta. Os números dependem do objetivo da
conta, que a IA pergunta uma vez ao gestor: conversas no WhatsApp, cadastros, vendas,
perfil do Instagram ou tráfego para o site.

A IA nunca manda o relatório para o cliente: o gestor recebe e decide se encaminha.
"""

import re
import unicodedata
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.leitura_decisao import VISITA_PERFIL, montar_dados
from agente_trafego.db.models import ContaAnuncio, RelatorioDiario, StatusConta, Usuario
from agente_trafego.decisao.metricas import Totais, agregar
from agente_trafego.decisao.tipos import DadosConta
from agente_trafego.grafos.comando.estado import Saida
from agente_trafego.grafos.comando.numeros import inteiro, reais

log = structlog.get_logger()

CONVERSA = "onsite_conversion.messaging_conversation_started_7d"
PAGINA = "landing_page_view"
ZERO = Decimal(0)
DIAS_MEDIA = 7  # o custo de ontem é comparado com a média dos 7 dias antes
VARIACAO_MINIMA = 5  # % abaixo disso é "na média"
PALAVRAS_RESPOSTA = 8  # resposta à pergunta do objetivo

OBJETIVOS = {
    "conversas": "conversas no WhatsApp ou Direct",
    "cadastros": "cadastros (formulário ou site)",
    "vendas": "vendas no site",
    "perfil": "visitas e seguidores no Instagram",
    "trafego": "tráfego para o site",
}
_PALAVRAS = {  # em ordem: "vendas no whatsapp" é conversa, não venda no site
    "conversas": ("conversa", "whatsapp", "whats", "zap", "direct", "mensage", "atendimento"),
    "cadastros": ("cadastro", "lead", "formulario", "inscric"),
    "vendas": ("venda", "compra", "ecommerce", "e-commerce", "loja", "faturamento", "roas"),
    "perfil": ("seguidor", "perfil", "instagram", "engajamento", "reconhecimento", "alcance"),
    "trafego": ("trafego", "visita", "acesso", "site", "clique"),
}


def _sem_acento(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto.lower())
                   if unicodedata.category(c) != "Mn")  # fmt: skip


def objetivo_do_texto(texto: str) -> str | None:
    """O objetivo que o gestor escreveu ("é conversa no whats" -> conversas)."""
    t = _sem_acento(texto)
    for objetivo, palavras in _PALAVRAS.items():
        if any(p in t for p in palavras):
            return objetivo
    return None


def sugerir(dados: DadosConta) -> str | None:
    """O objetivo que os números da conta sugerem, para a pergunta já vir com um palpite."""
    fim = dados.hoje - timedelta(days=1)
    t = agregar(dados.dias, fim - timedelta(days=13), fim).get("conta")
    if t is None or not t.gasto:
        return None
    evento = (dados.evento_conversao or "").lower()
    if "purchase" in evento:
        return "vendas"
    if "lead" in evento or "complete_registration" in evento:
        return "cadastros"
    # o objetivo é onde o dinheiro está: gasto dos anúncios que trazem conversa ou visita
    gasto = {"conversas": ZERO, "perfil": ZERO}
    for linha in dados.dias:
        if fim - timedelta(days=13) <= linha.data <= fim:
            if linha.acoes.get(CONVERSA):
                gasto["conversas"] += linha.gasto
            elif linha.acoes.get(VISITA_PERFIL):
                gasto["perfil"] += linha.gasto
    melhor = max(gasto, key=lambda k: gasto[k])
    return melhor if gasto[melhor] else None


# --- texto do relatório ---


def _cpr(gasto: Decimal, n: Decimal) -> Decimal | None:
    return gasto / n if n else None


def _comparacao(ontem: Decimal | None, media: Decimal | None) -> str:
    if ontem is None or not media:
        return ""
    dif = (ontem - media) / media * 100
    if abs(dif) < VARIACAO_MINIMA:
        return " (na média dos 7 dias anteriores)"
    lado = "abaixo" if dif < 0 else "acima"
    return f" ({abs(dif):.0f}% {lado} da média dos 7 dias anteriores)"


def _custo(rotulo: str, gasto: Decimal, n: Decimal, semana: Totais | None, chave) -> str | None:
    custo = _cpr(gasto, n)
    if custo is None:
        return None
    media = _cpr(semana.gasto, chave(semana)) if semana else None
    return f"{rotulo}: {reais(custo)}{_comparacao(custo, media)}"


def seguidores_novos(conta: ContaAnuncio, hoje: date) -> int | None:
    """Diferença do total de seguidores entre a leitura de hoje e a de ontem (coleta das 6h)."""
    s = conta.seguidores or {}
    anterior = s.get("anterior") or {}
    if s.get("data") != hoje.isoformat() or not anterior:
        return None
    if anterior.get("data") != (hoje - timedelta(days=1)).isoformat():
        return None
    return int(s["total"]) - int(anterior["total"])


def texto(conta: ContaAnuncio, dados: DadosConta, objetivo: str | None = None) -> str:
    """O relatório de ontem, no formato para encaminhar."""
    ontem = dados.hoje - timedelta(days=1)
    t = agregar(dados.dias, ontem, ontem).get("conta") or Totais()
    semana = agregar(dados.dias, ontem - timedelta(days=DIAS_MEDIA),
                     ontem - timedelta(days=1)).get("conta")  # fmt: skip
    cabecalho = f"Relatório de ontem, {ontem:%d/%m}, {conta.nome}:"
    if not t.gasto:
        return f"{cabecalho}\nA conta não teve investimento ontem."
    objetivo = conta.objetivo or objetivo or sugerir(dados) or "conversas"
    linhas = [cabecalho, f"Investimento: {reais(t.gasto)}"]

    def acao(chave: str):
        return lambda x: x.acoes.get(chave, ZERO)

    if objetivo == "conversas":
        n = t.acoes.get(CONVERSA, ZERO)
        linhas.append(f"Conversas iniciadas: {inteiro(n)}")
        linhas.append(_custo("Custo por conversa", t.gasto, n, semana, acao(CONVERSA)))
    elif objetivo == "cadastros":
        linhas.append(f"Cadastros: {inteiro(t.conversoes)}")
        linhas.append(_custo("Custo por cadastro", t.gasto, t.conversoes, semana,
                             lambda x: x.conversoes))  # fmt: skip
    elif objetivo == "vendas":
        linhas.append(f"Vendas: {inteiro(t.conversoes)}")
        linhas.append(_custo("Custo por venda", t.gasto, t.conversoes, semana,
                             lambda x: x.conversoes))  # fmt: skip
        if t.receita:
            linhas.append(f"Faturamento: {reais(t.receita)}")
            linhas.append(f"Retorno sobre o investimento (ROAS): "
                          f"{(t.receita / t.gasto):.2f}".replace(".", ","))  # fmt: skip
    elif objetivo == "trafego":
        linhas.append(f"Cliques no link: {inteiro(t.cliques_link)}")
        linhas.append(_custo("Custo por clique", t.gasto, Decimal(t.cliques_link), semana,
                             lambda x: Decimal(x.cliques_link)))  # fmt: skip
        if t.acoes.get(PAGINA):
            linhas.append(f"Visitas à página: {inteiro(t.acoes[PAGINA])}")
    else:  # perfil
        linhas.append(f"Pessoas alcançadas: {inteiro(t.alcance)}")
    if objetivo != "trafego" and t.acoes.get(VISITA_PERFIL):
        linhas.append(f"Visitas ao perfil do Instagram: {inteiro(t.acoes[VISITA_PERFIL])}")
    if (novos := seguidores_novos(conta, dados.hoje)) is not None:
        linhas.append(f"Seguidores novos: {inteiro(novos)}" if novos >= 0
                      else f"Seguidores: {inteiro(-novos)} a menos que no dia anterior")  # fmt: skip
    return "\n".join(x for x in linhas if x)


# --- quem recebe ---


async def _linhas(session: AsyncSession, usuario: Usuario) -> dict[uuid.UUID, RelatorioDiario]:
    return {r.conta_id: r for r in (await session.scalars(select(RelatorioDiario).where(
        RelatorioDiario.organizacao_id == usuario.organizacao_id,
        RelatorioDiario.usuario_id == usuario.id,
    ))).all()}  # fmt: skip


async def _linha(session, usuario: Usuario, conta: ContaAnuncio) -> RelatorioDiario:
    r = (await _linhas(session, usuario)).get(conta.id)
    if r is None:
        r = RelatorioDiario(organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
                            conta_id=conta.id, ativo=True)  # fmt: skip
        session.add(r)
    return r


async def do_dia(
    session: AsyncSession, usuario: Usuario, agora: datetime, hoje: date
) -> list[tuple[RelatorioDiario, str]]:
    """Relatório de ontem de cada conta que investiu ontem, uma vez por dia, sem o gestor
    pedir. Fica de fora só a conta que o gestor desligou."""
    saida = []
    linhas = await _linhas(session, usuario)
    contas = sorted((c for c in await contas_visiveis(session, usuario)
                     if c.status != StatusConta.ENCERRADA), key=lambda c: c.nome)  # fmt: skip
    for conta in contas:
        r = linhas.get(conta.id)
        if r is not None and (not r.ativo or r.ultimo_envio == hoje):
            continue
        try:
            dados, _ = await montar_dados(session, conta, agora=agora)
        except Exception:
            log.exception("relatorio: não consegui ler a conta %s", conta.id)
            continue
        ontem = dados.hoje - timedelta(days=1)
        if not (agregar(dados.dias, ontem, ontem).get("conta") or Totais()).gasto:
            continue  # conta parada não gera relatório
        if r is None:
            r = RelatorioDiario(organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
                                conta_id=conta.id, ativo=True)  # fmt: skip
            session.add(r)
        saida.append((r, texto(conta, dados)))
    return saida


# --- conversa: objetivo e ligar/desligar ---

_BOTAO = re.compile(r"^relatorio:(ligar|nao):([0-9a-f-]{36})$")
_LIGAR = re.compile(
    r"\b(liga|ativa|quero|manda|mande|envia|envie)\w*\b.*\brelat[oó]rio", re.IGNORECASE
)
_DESLIGAR = re.compile(r"\b(desliga|desativa|para|pare|cancela|n[aã]o quero)\w*\b.*"
                       r"\brelat[oó]rio", re.IGNORECASE)  # fmt: skip
_AGORA = re.compile(r"\brelat[oó]rio\b.*\b(de ontem|agora)\b", re.IGNORECASE)
_OBJETIVO = re.compile(r"\bobjetivo\b", re.IGNORECASE)
_SE_RESUMO = re.compile(r"\bresumo\b", re.IGNORECASE)
_DEFINE_OBJETIVO = re.compile(r"\bobjetivo\b.*\b(é|e|eh|são|sao|agora)\b", re.IGNORECASE)


def eh_botao(texto_msg: str) -> bool:
    return bool(_BOTAO.match(texto_msg))


def pergunta_objetivo(conta: ContaAnuncio, palpite: str | None) -> str:
    base = (f"Qual o objetivo principal da {conta.nome}: conversas no WhatsApp, cadastros, "
            "vendas no site, seguidores no Instagram ou tráfego para o site?")  # fmt: skip
    if palpite:
        return f"{base} Pelos números, parece {OBJETIVOS[palpite]}."
    return base


def pendente_objetivo(conta: ContaAnuncio) -> dict:
    return {"tipo": "objetivo", "conta_id": str(conta.id)}


async def ligar(session: AsyncSession, usuario: Usuario, conta: ContaAnuncio) -> str:
    r = (await _linhas(session, usuario)).get(conta.id)
    if r is None or r.ativo:
        return (f"O relatório da {conta.nome} já vem todo dia de manhã, às "
                f"{usuario.resumo_hora}h, sempre que a conta investe no dia anterior.")  # fmt: skip
    r.ativo = True
    return (f"Combinado: o relatório de ontem da {conta.nome} volta a chegar todo dia às "
            f"{usuario.resumo_hora}h.")  # fmt: skip


async def desligar(session: AsyncSession, usuario: Usuario, conta: ContaAnuncio) -> str:
    r = await _linha(session, usuario, conta)
    if not r.ativo:
        return f"O relatório diário da {conta.nome} já está desligado."
    r.ativo = False
    return (f"Desliguei o relatório diário da {conta.nome}. Para voltar, é só me pedir: liga o "
            "relatório dessa conta.")  # fmt: skip


def _conta_citada(texto_msg: str, contas: list[ContaAnuncio]) -> ContaAnuncio | None:
    t = _sem_acento(texto_msg)
    achadas = [c for c in contas if _sem_acento(c.nome) in t]
    if len(achadas) == 1:
        return achadas[0]
    palavras = set(re.findall(r"[a-z0-9]{4,}", t)) - {"conta", "relatorio", "diario", "ontem",
                                                       "objetivo", "liga", "desliga", "manda"}  # fmt: skip
    pontos = []
    for c in contas:
        nome = set(re.findall(r"[a-z0-9]{4,}", _sem_acento(c.nome)))
        if n := len(nome & palavras):
            pontos.append((n, c))
    pontos.sort(key=lambda x: -x[0])
    if pontos and (len(pontos) == 1 or pontos[0][0] > pontos[1][0]):
        return pontos[0][1]
    return None


async def _conta_do_pedido(session, usuario, conversa, texto_msg) -> ContaAnuncio | None:
    contas = [c for c in await contas_visiveis(session, usuario)
              if c.status != StatusConta.ENCERRADA]  # fmt: skip
    if (c := _conta_citada(texto_msg, contas)) is not None:
        return c
    ultima = getattr(conversa, "ultima_conta_id", None)
    return next((c for c in contas if c.id == ultima), None)


def pede(texto_msg: str) -> str | None:
    """ligar | desligar | agora | objetivo, quando a mensagem é sobre o relatório diário."""
    if _SE_RESUMO.search(texto_msg) and not re.search(r"relat[oó]rio", texto_msg, re.IGNORECASE):
        return None
    if _DESLIGAR.search(texto_msg):
        return "desligar"
    if _AGORA.search(texto_msg):
        return "agora"
    if _LIGAR.search(texto_msg):
        return "ligar"
    afirma = _DEFINE_OBJETIVO.search(texto_msg) and not texto_msg.rstrip().endswith("?")
    depois = re.split(r"objetivo", texto_msg, flags=re.IGNORECASE)[-1]
    if afirma and objetivo_do_texto(depois):
        return "objetivo"  # "o objetivo da conta X é vendas" (pergunta não conta)
    return None


async def responder_pedido(
    session: AsyncSession,
    usuario: Usuario,
    conversa,
    texto_msg: str,
    pedido: str,
    agora: datetime,
    marcar,
) -> Saida:
    conta = await _conta_do_pedido(session, usuario, conversa, texto_msg)
    if conta is None:
        return Saida([("De qual conta? Me manda o nome, por exemplo: liga o relatório diário da "
                      "conta X.")])  # fmt: skip
    if pedido == "desligar":
        return Saida([await desligar(session, usuario, conta)])
    if pedido == "objetivo":
        conta.objetivo = objetivo_do_texto(
            re.split(r"objetivo", texto_msg, flags=re.IGNORECASE)[-1]
        )
        conta.objetivo_perguntado_em = conta.objetivo_perguntado_em or agora
        return Saida([(f"Anotado: o objetivo da {conta.nome} é {OBJETIVOS[conta.objetivo]}. "
                      "Vou usar isso nas análises e no relatório diário.")])  # fmt: skip
    if pedido == "agora":
        dados, _ = await montar_dados(session, conta, agora=agora)
        return Saida([texto(conta, dados)])
    return Saida([await ligar(session, usuario, conta)])


async def responder_objetivo(
    session: AsyncSession,
    usuario: Usuario,
    pendente: dict,
    texto_msg: str,
    contas: list[ContaAnuncio],
    agora,
) -> Saida | None:
    """Resposta à pergunta do objetivo. None se a mensagem não diz um objetivo.

    Só vale resposta curta ("conversas no whats") ou que fale em objetivo: uma frase longa
    que cita o Instagram é outro assunto, não a resposta.
    """
    if len(texto_msg.split()) > PALAVRAS_RESPOSTA and not _OBJETIVO.search(texto_msg):
        return None
    objetivo = objetivo_do_texto(texto_msg)
    if objetivo is None:
        return None
    conta = next((c for c in contas if str(c.id) == pendente["conta_id"]), None)
    if conta is None:
        return Saida(["Você não tem mais acesso a essa conta."])
    conta.objetivo = objetivo
    return Saida(
        [
            (
                f"Anotado: o objetivo da {conta.nome} é {OBJETIVOS[objetivo]}. O relatório "
                "que chega todo dia de manhã passa a trazer os números desse objetivo."
            )
        ]
    )


async def responder_botao(session: AsyncSession, usuario: Usuario, texto_msg: str) -> Saida:
    m = _BOTAO.match(texto_msg)
    acao, conta_id = m.group(1), uuid.UUID(m.group(2))
    conta = next((c for c in await contas_visiveis(session, usuario) if c.id == conta_id), None)
    if conta is None:
        return Saida(["Você não tem mais acesso a essa conta."])
    if acao == "nao":
        return Saida([await desligar(session, usuario, conta)])
    return Saida([await ligar(session, usuario, conta)])


GASTO_MINIMO_PERGUNTA = Decimal(1)


def deve_perguntar(conta: ContaAnuncio | None, media7: Decimal | None) -> bool:
    """Uma vez por conta: pergunta o objetivo quando a conta gasta e ele não está definido."""
    return (conta is not None and conta.objetivo is None and conta.objetivo_perguntado_em is None
            and media7 is not None and media7 >= GASTO_MINIMO_PERGUNTA)  # fmt: skip


__all__ = [
    "OBJETIVOS",
    "deve_perguntar",
    "do_dia",
    "eh_botao",
    "objetivo_do_texto",
    "pede",
    "pergunta_objetivo",
    "responder_botao",
    "responder_objetivo",
    "responder_pedido",
    "sugerir",
    "texto",
]
