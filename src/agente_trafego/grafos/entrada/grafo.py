"""Grafo de Entrada (ARQUITETURA.md, seção 7.1): toda mensagem do gestor passa por aqui.

Passos, em ordem:
1. `normalizar`: texto, resposta de botão ou áudio transcrito viram um texto só (o canal
   faz a transcrição antes; aqui chega texto).
2. `proteger_segredo`: se a mensagem parece um token ou chave, ela não segue para o LLM
   e o gestor é avisado (guardrail 6). O canal também não grava o conteúdo.
3. `responder_pendente`: se a IA fez uma pergunta ou pediu confirmação há menos de 30
   minutos, a mensagem é tratada como resposta a ela.
4. `encaminhar`: o resto vai para o Grafo de Comando.

Quem é o usuário (telefone) e se está ativo, o canal já resolveu antes de chamar.
"""

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego import equipe
from agente_trafego.atualizar_contas import atualizar_contas
from agente_trafego.conhecimento import BaseConhecimento
from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.conversa import (
    historico,
    marcar_pendente,
    obter_conversa,
    pendente_valido,
    recomecar,
)
from agente_trafego.db.models import Conexao, Plataforma, StatusConexao, Usuario
from agente_trafego.escrita import ajustes, criativo, lote, publicacao
from agente_trafego.grafos.comando.estado import EstadoComando, Saida
from agente_trafego.grafos.comando.grafo import GRAFO
from agente_trafego.grafos.comando.nos.registrar import gravar, resposta_confirmacao
from agente_trafego.grafos.comando.nos.resolver import escolher_opcao
from agente_trafego.grafos.comando.oferta import registrar_recusa
from agente_trafego.grafos.comando.pedido import Pedido
from agente_trafego.grafos.comando.textos import CANCELADO, ERRO, NOVA_CONVERSA
from agente_trafego.integracoes.meta.cliente import get_fabrica_meta
from agente_trafego.llm.base import LLM
from agente_trafego.onboarding import oferecer_reconexao, pedir_conexao
from agente_trafego.resumo import acompanhamento, relatorio, semanal
from agente_trafego.resumo import envio as resumo
from agente_trafego.seguranca.cripto import get_cifrador

log = logging.getLogger(__name__)

# Tokens da Meta (EAA...), chaves da Anthropic, da AWS e sequências longas sem espaço.
_SEGREDO = re.compile(
    r"\bEAA[A-Za-z0-9]{40,}|\bsk-ant-[A-Za-z0-9_-]{20,}|\bAKIA[0-9A-Z]{16}\b"
    r"|\b(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{60,}\b"
)
AVISO_SEGREDO = (
    "Essa mensagem parece ter um token ou uma chave de acesso. Não guardei e não li o "
    "conteúdo. Por segurança, não mande credenciais por aqui: se ela vazou, gere outra no "
    "painel de onde ela veio. A conexão com a Meta é feita pelo botão de login, nunca colando token."
)


def parece_segredo(texto: str) -> bool:
    return bool(_SEGREDO.search(texto))


@dataclass
class Contexto:
    llm: LLM
    base: BaseConhecimento | None = None
    usar_rascunhos: bool = False
    # Para criar anúncios: baixar a mídia do WhatsApp e falar com a Meta. Vazios, usam os
    # padrões do servidor (os testes injetam versões falsas).
    whatsapp: Any = None
    cifrador: Any = None
    fabrica: Any = None
    escrita_ativa: bool | None = None  # None: segue a configuração do servidor


_NOVA_CONVERSA = re.compile(
    r"^\W*(/?nova conversa|/?novo assunto|/nova|/reset|recome[cç]ar|come[cç]ar de novo)\W*$",
    re.IGNORECASE,
)


def eh_nova_conversa(texto: str) -> bool:
    return bool(_NOVA_CONVERSA.match(texto.strip()))


# Pedido para conectar o Facebook de novo (trocar de login, liberar páginas ou contas novas).
_RECONECTAR = re.compile(
    r"\b(re-?conect\w*|conect\w* (o |meu |outro )?(face|facebook|fb)\b"
    r"|(bot[aã]o|link) (de |da |pra |para )?(conex[aã]o|conectar)"
    r"|(trocar|mudar) (o |de )?(login|conta) do (face|facebook))",
    re.IGNORECASE,
)


def pede_reconexao(texto: str) -> bool:
    return bool(_RECONECTAR.search(texto))


# Pedido para atualizar a lista de contas (conta nova liberada na BM).
_ATUALIZAR_CONTAS = re.compile(
    r"\b(atualiz\w* (as |minhas |meus |os )?(contas|acessos|permiss\w+)"
    r"|(tenho|chegou|entrou|liberaram|tem) (uma |umas )?(conta|contas) nova"
    r"|nova(s)? conta(s)?\b.*\b(apar\w+|enxerg\w+|ver|v[eê])"
    r"|puxa\w* (as )?(contas|novas contas))",
    re.IGNORECASE,
)


def pede_atualizar_contas(texto: str) -> bool:
    return bool(_ATUALIZAR_CONTAS.search(texto))


async def _estado_base(
    session: AsyncSession, usuario: Usuario, texto: str, agora: datetime, ctx: Contexto
) -> EstadoComando:
    conversa = await obter_conversa(session, usuario)
    contas = sorted(await contas_visiveis(session, usuario), key=lambda c: c.nome.lower())
    return EstadoComando(
        session=session, usuario=usuario, conversa=conversa, agora=agora, texto=texto,
        historico=await historico(session, usuario, agora, conversa.historico_desde),
        llm=ctx.llm, base=ctx.base,
        usar_rascunhos=ctx.usar_rascunhos, contas=contas, pedido=None, conta=None,
        objeto=None, dados=None, saida=None, ctx=ctx,
    )  # fmt: skip


async def _responder_pendente(estado: EstadoComando, pendente: dict) -> Saida | None:
    """Devolve a resposta se a mensagem respondeu ao pendente; None se é pedido novo."""
    conversa, texto = estado["conversa"], estado["texto"]
    if pendente["tipo"] == "objetivo":  # resposta à pergunta do objetivo da conta
        marcar_pendente(conversa, None, estado["agora"])
        return await relatorio.responder_objetivo(estado["session"], estado["usuario"],
                                                  pendente, texto, estado["contas"],
                                                  estado["agora"])  # fmt: skip
    if pendente["tipo"] == "confirmar":
        decisao = resposta_confirmacao(texto)
        if decisao is None:
            marcar_pendente(conversa, None, estado["agora"])
            return None
        marcar_pendente(conversa, None, estado["agora"])
        if not decisao:
            if pendente.get("oferta"):  # não oferece o mesmo fato de novo
                registrar_recusa(conversa, pendente, estado["agora"])
                return Saida(["Combinado, não anoto."])
            return Saida([CANCELADO])
        conta = next((c for c in estado["contas"] if str(c.id) == pendente["conta_id"]), None)
        if conta is None:  # perdeu o acesso entre a pergunta e o sim
            return Saida(["Você não tem mais acesso a essa conta, então não anotei."])
        return await gravar(estado, pendente, conta)

    escolha = escolher_opcao(texto, pendente.get("opcoes", []))
    marcar_pendente(conversa, None, estado["agora"])
    if escolha is None:
        return None
    pedido = Pedido.model_validate(pendente["pedido"])
    pedido.conta, pedido.conta_citada = escolha.get("conta"), None
    if escolha.get("objeto"):
        pedido.objeto = escolha["objeto"]
    final = await GRAFO.ainvoke({**estado, "texto": pendente.get("texto_original", texto),
                                 "pedido_pronto": pedido})  # fmt: skip
    return final.get("saida")


async def precisa_conectar(session: AsyncSession, usuario: Usuario) -> bool:
    """Sem Facebook conectado (ou com o acesso vencido), a conversa começa pela conexão.
    Quem já enxerga contas por outro caminho (carteira da agência) segue conversando."""
    conexao = await session.scalar(
        select(Conexao).where(
            Conexao.organizacao_id == usuario.organizacao_id,
            Conexao.usuario_id == usuario.id,
            Conexao.plataforma == Plataforma.META,
        )
    )
    if conexao is not None:
        return conexao.status != StatusConexao.ATIVA
    return not await contas_visiveis(session, usuario)


async def processar(
    session: AsyncSession,
    usuario: Usuario,
    texto: str,
    *,
    agora: datetime,
    ctx: Contexto,
) -> Saida:
    """Responde a uma mensagem do gestor. Grava só o estado da conversa e o que ele confirmar."""
    texto = (texto or "").strip()
    if not texto:
        return Saida(["Não recebi texto nessa mensagem. Pode escrever de novo?"])
    if parece_segredo(texto):
        log.warning("mensagem com cara de segredo descartada (usuario=%s)", usuario.id)
        return Saida([AVISO_SEGREDO])
    if equipe.eh_botao(texto):  # convite para o time: vale mesmo sem Facebook conectado
        try:
            return await equipe.responder_botao(session, usuario, texto, agora=agora, ctx=ctx)
        except Exception:
            log.exception("falha no convite do time (usuario=%s)", usuario.id)
            return Saida([ERRO])
    if (convite := equipe.pedido_de_convite(texto)) is not None:
        from agente_trafego.canais.whatsapp.cliente import get_whatsapp

        return await equipe.convidar(session, usuario, *convite, agora,
                                     ctx.whatsapp or get_whatsapp())  # fmt: skip
    saida = await _processar(session, usuario, texto, agora=agora, ctx=ctx)
    try:
        return await equipe.anexar_convite(session, usuario, saida, agora)
    except Exception:
        log.exception("falha ao mostrar convite do time (usuario=%s)", usuario.id)
        return saida


async def _processar(
    session: AsyncSession, usuario: Usuario, texto: str, *, agora: datetime, ctx: Contexto
) -> Saida:
    if await precisa_conectar(session, usuario):
        convite = await equipe.convite_pendente(session, usuario, agora)
        if convite is not None and convite.mostrado_em is None:  # entrar no time vem antes
            return await equipe.mostrar(session, convite, agora)
        return await pedir_conexao(session, usuario, agora, texto=texto, llm=ctx.llm)
    if pede_atualizar_contas(texto):
        return await atualizar_contas(
            session, usuario, agora, cifrador=get_cifrador(), fabrica=get_fabrica_meta()
        )
    if pede_reconexao(texto):
        return await oferecer_reconexao(session, usuario, agora)
    if eh_nova_conversa(texto):
        recomecar(await obter_conversa(session, usuario), agora)
        return Saida([NOVA_CONVERSA])
    if semanal.eh_botao(texto):
        return await semanal.responder(session, usuario, agora)
    if acompanhamento.eh_botao(texto):
        return await acompanhamento.responder(session, usuario, texto, resumo.dia_local(agora))
    if resumo.eh_botao(texto):
        try:
            return await resumo.responder(session, usuario, texto, agora=agora, ctx=ctx)
        except Exception:
            log.exception("falha no botão do resumo (usuario=%s)", usuario.id)
            return Saida([ERRO])
    if relatorio.eh_botao(texto):
        return await relatorio.responder_botao(session, usuario, texto)
    if (pedido_rel := relatorio.pede(texto)) is not None:
        try:
            return await relatorio.responder_pedido(
                session,
                usuario,
                await obter_conversa(session, usuario),
                texto,
                pedido_rel,
                agora,
                marcar_pendente,
            )
        except Exception:
            log.exception("falha no relatório diário (usuario=%s)", usuario.id)
            return Saida([ERRO])
    if (pref := resumo.preferencia(usuario, texto)) is not None:
        return pref
    conversa = await obter_conversa(session, usuario)
    for modulo in (criativo, lote, ajustes):  # proposta de escrita esperando resposta
        if modulo.em_andamento(conversa, texto, agora):
            try:
                saida = await modulo.responder(session, usuario, texto, agora=agora, ctx=ctx)
            except Exception:
                log.exception("falha na escrita (usuario=%s)", usuario.id)
                return Saida([ERRO])
            if saida is not None:
                return saida
    if publicacao.pede_para_subir(texto):  # link de post do Instagram: vira anúncio
        posts, resto = publicacao.links(texto), publicacao.sem_links(texto) or None
        try:
            if len(posts) > 1:
                return await lote.receber_lote(session, usuario, midias=posts, legenda=resto,
                                               agora=agora, ctx=ctx)  # fmt: skip
            return await criativo.receber_post(session, usuario, post=posts[0], legenda=resto,
                                               agora=agora, ctx=ctx)  # fmt: skip
        except Exception:
            log.exception("falha ao receber post do Instagram (usuario=%s)", usuario.id)
            return Saida([ERRO])
    estado = await _estado_base(session, usuario, texto, agora, ctx)
    try:
        pendente = pendente_valido(estado["conversa"], agora)
        if pendente:
            saida = await _responder_pendente(estado, pendente)
            if saida is not None:
                return saida
        final = await GRAFO.ainvoke(estado)
        return final.get("saida") or Saida([ERRO])
    except Exception:
        log.exception("falha ao processar mensagem (usuario=%s)", usuario.id)
        return Saida([ERRO])


def novo_id() -> str:
    return f"local-{uuid.uuid4().hex}"
