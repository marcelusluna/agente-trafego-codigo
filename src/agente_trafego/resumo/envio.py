"""Envio do resumo da manhã e respostas aos botões dele.

Roda de hora em hora entre 7h e 12h (Brasília). Cada gestor recebe no máximo um por
dia, na hora que escolheu (8h por padrão). Se ele estiver no meio de uma conversa, o
resumo espera a próxima rodada para não interromper. Dentro da janela de 24 horas do
WhatsApp vão os itens direto, cada um com seus botões; fora dela vai a mensagem modelo
com o botão "Ver resumo", e os itens chegam quando ele toca.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.contas import contas_visiveis, regras_vigentes
from agente_trafego.db.conversa import obter_conversa, pendente_valido
from agente_trafego.db.leitura_decisao import montar_dados
from agente_trafego.db.models import (
    AcaoExecutada,
    ContaAnuncio,
    DirecaoMensagem,
    MensagemWhatsApp,
    ObjetoAnuncio,
    ResumoDiario,
    StatusAcao,
    StatusUsuario,
    TipoObjetoAnuncio,
    Usuario,
)
from agente_trafego.db.models.conta import StatusConta
from agente_trafego.db.repositorios import registrar_mensagem
from agente_trafego.escrita.comum import contas_ativas
from agente_trafego.grafos.comando.estado import Saida
from agente_trafego.resumo import acompanhamento, relatorio
from agente_trafego.resumo.deteccao import TIPOS_RITMO, detectar, ordenar
from agente_trafego.resumo.texto import mensagens, resultado_da_acao

log = logging.getLogger(__name__)

FUSO = ZoneInfo("America/Sao_Paulo")
HORAS_PERMITIDAS = range(7, 13)
TOLERANCIA_H = 4  # depois da hora escolhida, tenta até 4 rodadas
CONVERSA_RECENTE = timedelta(minutes=30)
JANELA_WHATSAPP = timedelta(hours=24)
DIAS_SEM_REPETIR = 7
MODELO = "resumo_do_dia"
VER = "resumo:ver"


@dataclass
class ResultadoResumo:
    enviados: list[str] = field(default_factory=list)
    modelos: list[str] = field(default_factory=list)
    adiados: list[str] = field(default_factory=list)
    falhas: list[str] = field(default_factory=list)


def dia_local(agora: datetime) -> date:
    return agora.astimezone(FUSO).date()


def na_hora(usuario: Usuario, agora: datetime) -> bool:
    hora = agora.astimezone(FUSO).hour
    return usuario.resumo_hora <= hora < usuario.resumo_hora + TOLERANCIA_H


async def _ultima_entrada(session: AsyncSession, u: Usuario) -> datetime | None:
    return await session.scalar(
        select(func.max(MensagemWhatsApp.criado_em)).where(
            MensagemWhatsApp.organizacao_id == u.organizacao_id,
            MensagemWhatsApp.usuario_id == u.id,
            MensagemWhatsApp.direcao == DirecaoMensagem.ENTRADA,
        )
    )


async def _vistos(session: AsyncSession, u: Usuario, hoje: date) -> set[str]:
    linhas = await session.scalars(
        select(ResumoDiario.vistos).where(
            ResumoDiario.organizacao_id == u.organizacao_id,
            ResumoDiario.usuario_id == u.id,
            ResumoDiario.data >= hoje - timedelta(days=DIAS_SEM_REPETIR),
        )
    )
    return {c for vistos in linhas for c in (vistos or [])}


async def _avisos_da_semana(session: AsyncSession, u: Usuario, hoje: date) -> set[str]:
    """Chaves de ritmo do mês já mandadas nos últimos 7 dias: o aviso não vira rotina."""
    linhas = await session.scalars(
        select(ResumoDiario.itens).where(
            ResumoDiario.organizacao_id == u.organizacao_id,
            ResumoDiario.usuario_id == u.id,
            ResumoDiario.data >= hoje - timedelta(days=7),
            ResumoDiario.data < hoje,
        )
    )
    return {
        i.get("chave") for itens in linhas for i in (itens or []) if i.get("tipo") in TIPOS_RITMO
    }


async def _mexidos(session: AsyncSession, u: Usuario, agora: datetime) -> set[str]:
    """Objetos que alguém já mexeu pela IA nos últimos 2 dias: não aponta de novo."""
    acoes = await session.scalars(
        select(AcaoExecutada).where(
            AcaoExecutada.organizacao_id == u.organizacao_id,
            AcaoExecutada.status == StatusAcao.OK,
            AcaoExecutada.executada_em >= agora - timedelta(days=2),
        )
    )
    ids = set()
    for a in acoes:
        for chave in ("objeto", "alvo"):
            if (a.pedido or {}).get(chave):
                ids.add(a.pedido[chave]["id"])
    return ids


async def _reprovados(session: AsyncSession, conta: ContaAnuncio) -> list[tuple[str, str, list]]:
    linhas = await session.execute(
        select(ObjetoAnuncio.externo_id, ObjetoAnuncio.nome, ObjetoAnuncio.detalhes).where(
            ObjetoAnuncio.organizacao_id == conta.organizacao_id,
            ObjetoAnuncio.conta_id == conta.id,
            ObjetoAnuncio.tipo == TipoObjetoAnuncio.ANUNCIO,
            ObjetoAnuncio.status == "disapproved",
        )
    )
    return [(i, n, (d or {}).get("motivo_reprovacao") or []) for i, n, d in linhas]


async def _ultima_acao(session: AsyncSession, u: Usuario, agora: datetime) -> AcaoExecutada | None:
    return await session.scalar(
        select(AcaoExecutada).where(
            AcaoExecutada.organizacao_id == u.organizacao_id,
            AcaoExecutada.pedido_por == u.id,
            AcaoExecutada.status == StatusAcao.OK,
            AcaoExecutada.tipo.in_(("pausar", "orcamento")),
            AcaoExecutada.executada_em <= agora - timedelta(days=2),
            AcaoExecutada.executada_em >= agora - timedelta(days=8),
        ).order_by(AcaoExecutada.executada_em.desc()).limit(1)
    )  # fmt: skip


async def montar(session: AsyncSession, usuario: Usuario, agora: datetime):
    """Itens do dia (até 3, já ordenados), quantas contas ativas e a linha do resultado."""
    # Contas bloqueadas entram também: conta que parou de entregar é o ponto mais caro do dia.
    contas = sorted((c for c in await contas_visiveis(session, usuario)
                     if c.status != StatusConta.ENCERRADA), key=lambda c: c.nome)  # fmt: skip
    hoje = dia_local(agora)
    vistos, mexidos = await _vistos(session, usuario, hoje), await _mexidos(session, usuario, agora)
    vistos |= await _avisos_da_semana(session, usuario, hoje)
    ultima = await _ultima_acao(session, usuario, agora)
    acomps = await acompanhamento.em_curso(session, usuario, hoje)
    todos, resultado = [], None
    for conta in contas:
        try:
            dados, _ = await montar_dados(session, conta, agora=agora)
        except Exception:
            log.exception("resumo: não consegui ler a conta %s", conta.id)
            continue
        regras = await regras_vigentes(session, organizacao_id=conta.organizacao_id,
                                       conta_id=conta.id)  # fmt: skip
        alvo = regras.alvo_cpa if regras and regras.metrica_principal == "cpa" else None
        itens = detectar(dados, conta_id=str(conta.id), conta_nome=conta.nome, alvo_cpa=alvo,
                         reprovados=await _reprovados(session, conta), saude=conta.saude,
                         verba=conta.verba_mensal, meta=conta.meta_resultados_mes)  # fmt: skip
        itens, retornos = acompanhamento.separar(acomps, str(conta.id), itens, dados, hoje)
        todos += retornos + [i for i in itens if not set(i.objetos) & mexidos]
        if ultima is not None and ultima.conta_id == conta.id:
            resultado = resultado_da_acao(dados, ultima.pedido or {},
                                          ultima.executada_em.astimezone(FUSO).date())  # fmt: skip
    ativas = sum(1 for c in contas if c.status == StatusConta.ATIVA)
    return ordenar(todos, vistos), ativas, resultado


def _primeiro(u: Usuario) -> str:
    return u.nome.split()[0] if u.nome else "Oi"


async def _registrar(session, u: Usuario, ids: list[str], texto: str) -> None:
    for wa_id in ids:
        await registrar_mensagem(
            session, organizacao_id=u.organizacao_id, usuario_id=u.id, wa_message_id=wa_id,
            direcao=DirecaoMensagem.SAIDA, tipo="text", conteudo=texto,
        )  # fmt: skip


async def _linha_do_dia(session, u: Usuario, hoje: date) -> ResumoDiario | None:
    return await session.scalar(
        select(ResumoDiario).where(
            ResumoDiario.organizacao_id == u.organizacao_id,
            ResumoDiario.usuario_id == u.id,
            ResumoDiario.data == hoje,
        )
    )


async def enviar_resumos(session: AsyncSession, whatsapp, agora: datetime) -> ResultadoResumo:
    r = ResultadoResumo()
    hoje = dia_local(agora)
    usuarios = (await session.scalars(
        select(Usuario).where(Usuario.status == StatusUsuario.ATIVO,
                              Usuario.telefone_whatsapp.is_not(None))
    )).all()  # fmt: skip
    for u in usuarios:
        if not na_hora(u, agora):
            continue
        linha = await _linha_do_dia(session, u, hoje)
        if linha is not None and linha.status != "adiado":
            continue
        try:
            await _resumo_de(session, whatsapp, u, agora, hoje, linha, r)
        except Exception:
            log.exception("resumo falhou (usuario=%s)", u.id)
            r.falhas.append(str(u.id))
        await session.commit()
    return r


async def _resumo_de(session, whatsapp, u, agora, hoje, linha, r) -> None:
    conversa = await obter_conversa(session, u)
    ultima = await _ultima_entrada(session, u)
    if (ultima and agora - ultima < CONVERSA_RECENTE) or pendente_valido(conversa, agora):
        if linha is None:
            session.add(ResumoDiario(organizacao_id=u.organizacao_id, usuario_id=u.id,
                                     data=hoje, status="adiado", itens=[], vistos=[]))  # fmt: skip
        r.adiados.append(str(u.id))
        return
    itens, n_contas, resultado = await montar(session, u, agora)
    if n_contas == 0:
        return
    if not u.resumo_ativo:  # só o relatório diário
        itens, resultado = [], None
    relatorios = await relatorio.do_dia(session, u, agora, hoje)
    if linha is None:
        linha = ResumoDiario(organizacao_id=u.organizacao_id, usuario_id=u.id, data=hoje,
                             status="adiado", itens=[], vistos=[])  # fmt: skip
        session.add(linha)
    linha.itens = [i.para_json() for i in itens]
    await acompanhamento.aplicar(session, u, itens, hoje)
    if resultado:
        linha.itens.append({"resultado": resultado})
    linha.itens += [{"relatorio": t} for _, t in relatorios]
    for rel, _ in relatorios:
        rel.ultimo_envio = hoje
    dentro = ultima is not None and agora - ultima < JANELA_WHATSAPP
    if dentro:
        partes = (mensagens(_primeiro(u), linha.itens_validos(), n_contas, resultado)
                  if u.resumo_ativo else [])  # fmt: skip
        for texto, botoes in partes + [(t, []) for _, t in relatorios]:
            if botoes:
                ids = await whatsapp.enviar_botoes(u.telefone_whatsapp, texto,
                                                   [(b.id, b.titulo) for b in botoes])  # fmt: skip
            else:
                ids = await whatsapp.enviar_texto(u.telefone_whatsapp, texto)
            await _registrar(session, u, ids, texto)
        linha.status = "enviado" if itens or relatorios else "sem_itens"
        r.enviados.append(str(u.id))
    elif itens or relatorios:
        pontos = chamada_do_modelo(len(itens), len(relatorios))
        texto = f"[modelo {MODELO}] {_primeiro(u)}, {pontos}"
        ids = await whatsapp.enviar_modelo(u.telefone_whatsapp, MODELO, [_primeiro(u), pontos],
                                           botao_resposta=VER)  # fmt: skip
        await _registrar(session, u, ids, texto)
        linha.status = "aguardando_ver"
        r.modelos.append(str(u.id))
    else:
        linha.status = "sem_itens"  # dia tranquilo fora da janela: não puxa conversa
    linha.enviado_em = agora


def chamada_do_modelo(n_itens: int, n_relatorios: int) -> str:
    """O {{2}} da mensagem modelo: pontos do dia e relatórios prontos."""
    partes = []
    if n_itens:
        partes.append("1 ponto pede atenção nas suas contas" if n_itens == 1
                      else f"{n_itens} pontos pedem atenção nas suas contas")  # fmt: skip
    if n_relatorios:
        partes.append("o relatório de ontem está pronto" if n_relatorios == 1
                      else f"os relatórios de ontem de {n_relatorios} contas estão prontos")  # fmt: skip
    return " e ".join(partes)


# --- respostas aos botões ---

_BOTAO = re.compile(r"^resumo:(ver|visto|pausar|outra)(?::(\d))?$")


def eh_botao(texto: str) -> bool:
    return bool(_BOTAO.match(texto))


async def _linha_recente(session, u: Usuario, agora: datetime) -> ResumoDiario | None:
    return await session.scalar(
        select(ResumoDiario).where(
            ResumoDiario.organizacao_id == u.organizacao_id,
            ResumoDiario.usuario_id == u.id,
            ResumoDiario.data >= dia_local(agora) - timedelta(days=1),
            ResumoDiario.status.in_(("enviado", "aguardando_ver", "visto")),
        ).order_by(ResumoDiario.data.desc()).limit(1)
    )  # fmt: skip


async def responder(session, usuario: Usuario, texto: str, *, agora: datetime, ctx) -> Saida:
    m = _BOTAO.match(texto)
    acao, indice = m.group(1), int(m.group(2)) if m.group(2) else None
    linha = await _linha_recente(session, usuario, agora)
    if linha is None:
        return Saida([("Esse resumo já passou. Amanhã cedo chega o próximo; se quiser, me "
                      "pergunta agora como estão as contas.")])  # fmt: skip
    itens = linha.itens_validos()
    if acao == "ver":
        n = len(await contas_ativas(session, usuario))
        partes = (mensagens(_primeiro(usuario), itens, n, linha.resultado())
                  if itens or not linha.relatorios() else [])  # fmt: skip
        partes += [(t, []) for t in linha.relatorios()]
        linha.status = "visto"
        return Saida([t for t, _ in partes], botoes_por_texto=[b for _, b in partes])
    if indice is None or indice >= len(itens):
        return Saida(["Não achei esse ponto do resumo. Me pergunta direto que eu olho."])
    item = itens[indice]
    hoje = dia_local(agora)
    com_escada = acompanhamento.tem_escada(item.get("tipo", ""))
    if acao in ("visto", "outra", "pausar"):
        linha.vistos = sorted({*linha.vistos, item["chave"]})
    if acao == "visto":
        if com_escada:
            return Saida([await acompanhamento.combinar_item(session, usuario, item, hoje)])
        return Saida(["Combinado, não volto nesse ponto nos próximos dias."])
    if acao == "outra":
        if not com_escada:
            return Saida(["Para esse ponto eu não tenho outro caminho além do que mandei."])
        return await acompanhamento.outra_do_item(session, usuario, item, hoje)
    if com_escada:  # pausar é a solução do degrau 0: a IA confere no prazo
        await acompanhamento.combinar_item(session, usuario, item, hoje)
    return await _pausar(session, usuario, item, agora=agora, ctx=ctx)


async def _pausar(session, usuario, item: dict[str, Any], *, agora, ctx) -> Saida:
    """O botão Pausar do resumo vira a mesma proposta da fase E, com confirmação."""
    from agente_trafego.escrita import ajustes
    from agente_trafego.grafos.comando.pedido import Pedido, TipoPedido

    conta = next((c for c in await contas_ativas(session, usuario)
                  if str(c.id) == item["conta_id"]), None)  # fmt: skip
    if conta is None or not item.get("acao"):
        return Saida(["Você não tem mais acesso a essa conta, ou ela não está ativa."])
    o = item["acao"]["objeto"]
    estado = {
        "pedido": Pedido(tipo=TipoPedido.ALTERAR, acao="pausar", objeto=o["nome"]),
        "conta": conta, "objeto": {"externo_id": o["id"], "nome": o["nome"], "tipo": o["tipo"]},
        "usuario": usuario, "session": session, "agora": agora,
        "conversa": await obter_conversa(session, usuario), "ctx": ctx,
    }  # fmt: skip
    return (await ajustes.propor(estado))["saida"]


# --- preferência pelo WhatsApp ---

_DESLIGAR = re.compile(r"\b(desliga|desativa|para|pare|cancela|n[aã]o quero)\w*\s+(o\s+)?resumo",
                       re.IGNORECASE)  # fmt: skip
_LIGAR = re.compile(r"\b(liga|ativa|volta|quero)\w*\s+(o\s+)?resumo", re.IGNORECASE)
_HORA = re.compile(r"\bresumo\b.*?\b(?:[àa]s|pras|para as)\s*(\d{1,2})\s*(?:h|:00|horas?)?\b",
                   re.IGNORECASE)  # fmt: skip


def preferencia(usuario: Usuario, texto: str) -> Saida | None:
    """Trata "manda o resumo às 7h", "desliga o resumo" e "liga o resumo"."""
    if (m := _HORA.search(texto)) is not None:
        hora = int(m.group(1))
        if hora not in HORAS_PERMITIDAS:
            return Saida(["Consigo mandar o resumo entre 7h e 12h. Qual hora prefere?"])
        usuario.resumo_hora, usuario.resumo_ativo = hora, True
        return Saida([f"Combinado: o resumo chega às {hora}h a partir de amanhã."])
    if _DESLIGAR.search(texto):
        usuario.resumo_ativo = False
        return Saida(['Desliguei o resumo da manhã. Para voltar, é só me mandar "liga o resumo".'])
    if _LIGAR.search(texto):
        usuario.resumo_ativo = True
        return Saida([f"Resumo da manhã ligado: chega às {usuario.resumo_hora}h."])
    return None
