import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    DateTime,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from agente_trafego.db.base import Base, OrganizacaoScoped, Timestamps, UUIDPk


class Cliente(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    """Empresa atendida pela organização (ARQUITETURA.md, seções 4.1 e 10.1).

    `apelidos` ajuda o Grafo de Entrada a descobrir de qual cliente uma mensagem fala.
    `ficha` guarda os dados estruturados do cliente, sempre validados por
    `memoria.ficha.FichaCliente` antes de gravar.
    """

    __tablename__ = "clientes"
    __table_args__ = (
        UniqueConstraint("organizacao_id", "nome", name="uq_clientes_organizacao_id_nome"),
        UniqueConstraint("organizacao_id", "id", name="uq_clientes_organizacao_id_id"),
    )

    nome: Mapped[str] = mapped_column(String(200), nullable=False)
    apelidos: Mapped[list[str]] = mapped_column(
        ARRAY(String(100)), nullable=False, default=list, server_default=text("'{}'")
    )
    nicho: Mapped[str | None] = mapped_column(String(100))
    ficha: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )


class Carteira(OrganizacaoScoped, Timestamps, Base):
    """Quem cuida de cada cliente (ARQUITETURA.md, seção 4.1).

    Uma carteira por cliente, com um gestor responsável e um coordenador. O coordenador
    é obrigatório para que sempre exista para quem escalar uma proposta sem resposta
    (seção 9.2); em agências pequenas, o admin faz esse papel. As FKs compostas com
    `organizacao_id` impedem no banco que a carteira aponte para outra organização.
    """

    __tablename__ = "carteiras"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organizacao_id", "cliente_id"],
            ["clientes.organizacao_id", "clientes.id"],
            name="fk_carteiras_cliente",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organizacao_id", "gestor_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_carteiras_gestor",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organizacao_id", "coordenador_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_carteiras_coordenador",
            ondelete="RESTRICT",
        ),
    )

    cliente_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    gestor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    coordenador_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
