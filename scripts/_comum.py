"""Funções compartilhadas pelos scripts de operação."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego import telefone
from agente_trafego.db.models import Usuario


async def resolver_usuario(
    session: AsyncSession, organizacao_id: uuid.UUID, ref: str
) -> Usuario | None:
    """Acha um usuário da organização pelo id (UUID) ou pelo telefone."""
    try:
        filtro = Usuario.id == uuid.UUID(ref)
    except ValueError:
        filtro = Usuario.telefone_whatsapp.in_(telefone.variantes(ref))
    return await session.scalar(
        select(Usuario).where(Usuario.organizacao_id == organizacao_id, filtro)
    )
