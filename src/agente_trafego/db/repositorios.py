import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego import telefone
from agente_trafego.db.models import DirecaoMensagem, MensagemWhatsApp, Organizacao, Usuario


async def usuario_por_telefone(
    session: AsyncSession, numero: str
) -> tuple[Usuario, Organizacao] | None:
    """Usuário dono do número de WhatsApp, junto com a organização dele.

    Aceita as variantes brasileiras com e sem o nono dígito (ver `telefone.variantes`).
    """
    linha = (
        await session.execute(
            select(Usuario, Organizacao)
            .join(Organizacao, Organizacao.id == Usuario.organizacao_id)
            .where(Usuario.telefone_whatsapp.in_(telefone.variantes(numero)))
        )
    ).first()
    return None if linha is None else (linha[0], linha[1])


async def registrar_mensagem(
    session: AsyncSession,
    *,
    organizacao_id: uuid.UUID,
    usuario_id: uuid.UUID,
    wa_message_id: str,
    direcao: DirecaoMensagem,
    tipo: str,
    conteudo: str | None,
    midia: dict | None = None,
) -> bool:
    """Grava a mensagem. Devolve False se ela já existia (reenvio da Meta)."""
    stmt = (
        insert(MensagemWhatsApp)
        .values(
            id=uuid.uuid4(),
            organizacao_id=organizacao_id,
            usuario_id=usuario_id,
            wa_message_id=wa_message_id,
            direcao=direcao,
            tipo=tipo,
            conteudo=conteudo,
            midia=midia,
            # hora real da gravação: no mesmo turno, a pergunta vem antes da resposta
            criado_em=func.clock_timestamp(),
        )
        .on_conflict_do_nothing(index_elements=["wa_message_id"])
        .returning(MensagemWhatsApp.id)
    )
    return (await session.scalar(stmt)) is not None
