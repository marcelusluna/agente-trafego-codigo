"""Leitura e gravação do estado da conversa e do histórico recente (ARQUITETURA.md, 7.2)."""

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.models import Conversa, DirecaoMensagem, MensagemWhatsApp, Usuario

VALIDADE_PENDENTE = timedelta(minutes=30)
HISTORICO_MENSAGENS = 10
# Conversa parada há mais que isso recomeça do zero: o assunto de ontem não contamina hoje.
JANELA_HISTORICO = timedelta(hours=6)


async def obter_conversa(session: AsyncSession, usuario: Usuario) -> Conversa:
    conversa = await session.scalar(select(Conversa).where(Conversa.usuario_id == usuario.id))
    if conversa is None:
        conversa = Conversa(
            id=uuid.uuid4(), organizacao_id=usuario.organizacao_id, usuario_id=usuario.id
        )
        session.add(conversa)
        await session.flush()
    return conversa


def pendente_valido(conversa: Conversa, agora: datetime) -> dict[str, Any] | None:
    if conversa.pendente and conversa.pendente_ate and conversa.pendente_ate > agora:
        return conversa.pendente
    return None


def marcar_pendente(conversa: Conversa, pendente: dict[str, Any] | None, agora: datetime) -> None:
    conversa.pendente = pendente
    conversa.pendente_ate = agora + VALIDADE_PENDENTE if pendente else None


def recomecar(conversa: Conversa, agora: datetime) -> None:
    """Nova conversa: esquece o histórico, a pergunta pendente e a conta em discussão.

    Não apaga mensagens nem o que o gestor ensinou; só deixa de usar o histórico antigo."""
    conversa.historico_desde = agora
    conversa.pendente = conversa.pendente_ate = None
    conversa.ultima_conta_id = None


async def historico(
    session: AsyncSession,
    usuario: Usuario,
    agora: datetime,
    desde: datetime | None = None,
    limite: int = HISTORICO_MENSAGENS,
) -> list[dict[str, str]]:
    """Últimas mensagens da conversa, da mais antiga para a mais nova, no formato do LLM.

    Só entram mensagens das últimas horas (`JANELA_HISTORICO`) e posteriores a um
    "nova conversa" (`desde`)."""
    inicio = max(x for x in (agora - JANELA_HISTORICO, desde) if x is not None)
    linhas = (
        await session.scalars(
            select(MensagemWhatsApp)
            .where(
                MensagemWhatsApp.organizacao_id == usuario.organizacao_id,
                MensagemWhatsApp.usuario_id == usuario.id,
                MensagemWhatsApp.conteudo.is_not(None),
                MensagemWhatsApp.criado_em > inicio,
            )
            # empate de horário (mensagens antigas do mesmo turno): a resposta é a mais nova
            .order_by(
                MensagemWhatsApp.criado_em.desc(),
                (MensagemWhatsApp.direcao == DirecaoMensagem.SAIDA).desc(),
            )
            .limit(limite)
        )
    ).all()
    papel = {DirecaoMensagem.ENTRADA: "user", DirecaoMensagem.SAIDA: "assistant"}
    return [{"role": papel[m.direcao], "content": m.conteudo or ""} for m in reversed(linhas)]
