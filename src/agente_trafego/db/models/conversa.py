"""Estado da conversa de cada usuário com o copiloto (ARQUITETURA.md, seções 5.5 e 7.2).

Uma linha por usuário. Guarda o que a próxima mensagem dele pode estar respondendo:
- `pendente`: pergunta de esclarecimento (com as opções oferecidas) ou ensinamento
  esperando confirmação. Vale até `pendente_ate`; depois disso a próxima mensagem é
  tratada como pedido novo.
- `ultima_conta_id`: a conta da última pergunta, para "e o CTR?" funcionar sem repetir
  a conta.
- `modo`: mentor (explica o porquê) ou direto (só o essencial).
- `historico_desde`: o gestor pediu "nova conversa"; mensagens anteriores não entram mais
  no contexto (nada é apagado).

O histórico das mensagens fica em `mensagens_whatsapp`; aqui só o estado.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from agente_trafego.db.base import Base, OrganizacaoScoped, Timestamps, UUIDPk


class Conversa(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    __tablename__ = "conversas"
    __table_args__ = (
        UniqueConstraint("usuario_id", name="uq_conversas_usuario_id"),
        ForeignKeyConstraint(
            ["organizacao_id", "usuario_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_conversas_usuario",
            ondelete="CASCADE",
        ),
        CheckConstraint("modo IN ('mentor', 'direto')", name="modo_valido"),
    )

    usuario_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    modo: Mapped[str] = mapped_column(
        String(10), nullable=False, default="mentor", server_default="mentor"
    )
    pendente: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    pendente_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    historico_desde: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Fatos que a IA ofereceu anotar e o gestor recusou ({conta_id, texto, em}).
    anotacoes_recusadas: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # Só uma lembrança: se a conta sumir, a conversa esquece (o acesso é conferido de novo
    # a cada pedido, então apontar para uma conta não dá permissão a nada).
    ultima_conta_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("contas_anuncio.id", ondelete="SET NULL")
    )
