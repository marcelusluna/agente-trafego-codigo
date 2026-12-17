"""Ações executadas nas plataformas de anúncio (ARQUITETURA.md, seções 7.6 e 14).

Toda escrita na Meta deixa uma linha aqui: quem pediu, em qual conta, o que foi pedido,
o que existia antes, o que ficou depois e se deu certo. A `chave_idempotencia` é única:
o mesmo pedido confirmado duas vezes (toque duplo, reenvio da Meta) não executa de novo.
"""

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKeyConstraint, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from agente_trafego.db.base import Base, OrganizacaoScoped, Timestamps, UUIDPk, pg_enum


class StatusAcao(enum.StrEnum):
    EM_ANDAMENTO = "em_andamento"
    OK = "ok"
    PARCIAL = "parcial"  # parte foi criada na plataforma e parte não
    FALHOU = "falhou"
    DIVERGENTE = "divergente"  # executou, mas a conferência leu algo diferente
    BLOQUEADA = "bloqueada"


class AcaoExecutada(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    __tablename__ = "acoes_executadas"
    __table_args__ = (
        UniqueConstraint("chave_idempotencia", name="uq_acoes_executadas_chave_idempotencia"),
        ForeignKeyConstraint(
            ["organizacao_id", "conta_id"],
            ["contas_anuncio.organizacao_id", "contas_anuncio.id"],
            name="fk_acoes_executadas_conta",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organizacao_id", "pedido_por"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_acoes_executadas_usuario",
            ondelete="SET NULL",
        ),
    )

    chave_idempotencia: Mapped[str] = mapped_column(String(80), nullable=False)
    conta_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    tipo: Mapped[str] = mapped_column(String(40), nullable=False)  # ex.: criar_anuncio
    origem: Mapped[str] = mapped_column(String(20), nullable=False)  # comando, proposta...
    pedido_por: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    objeto_externo_id: Mapped[str | None] = mapped_column(String(64))  # o que foi criado
    pedido: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    estado_antes: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    estado_depois: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[StatusAcao] = mapped_column(pg_enum(StatusAcao, "status_acao"), nullable=False)
    erro: Mapped[str | None] = mapped_column(Text)
    executada_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
