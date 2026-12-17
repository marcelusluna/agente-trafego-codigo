import enum
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKeyConstraint,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from agente_trafego.db.base import Base, OrganizacaoScoped, Timestamps, UUIDPk, pg_enum


class Papel(enum.StrEnum):
    """Papéis da seção 4.3 do ARQUITETURA.md."""

    ADMIN = "admin"
    COORDENADOR = "coordenador"
    GESTOR = "gestor"
    ASSISTENTE = "assistente"


class StatusUsuario(enum.StrEnum):
    ATIVO = "ativo"
    INATIVO = "inativo"


class Usuario(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    """Pessoa de uma organização (ARQUITETURA.md, seção 4.1).

    O webhook do WhatsApp identifica quem escreveu pelo `telefone_whatsapp`. Como a
    plataforma atende todos com um único número, o telefone é único na plataforma
    inteira, não só dentro da organização. O ID do Slack é único por organização.

    Assistentes não têm carteira própria: `gestor_responsavel_id` aponta o gestor com
    quem trabalham, e eles enxergam a carteira desse gestor (seção 4.3).
    """

    __tablename__ = "usuarios"
    __table_args__ = (
        # E.164 sem o '+': só dígitos, 10 a 15 caracteres (ex.: 5511999998888).
        CheckConstraint("telefone_whatsapp ~ '^[0-9]{10,15}$'", name="telefone_e164"),
        UniqueConstraint(
            "organizacao_id", "slack_user_id", name="uq_usuarios_organizacao_id_slack_user_id"
        ),
        # Alvo das FKs compostas: garante no banco que vínculos não cruzam organizações.
        UniqueConstraint("organizacao_id", "id", name="uq_usuarios_organizacao_id_id"),
        ForeignKeyConstraint(
            ["organizacao_id", "gestor_responsavel_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_usuarios_gestor_responsavel",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "gestor_responsavel_id IS NULL OR papel = 'assistente'",
            name="gestor_responsavel_so_assistente",
        ),
    )

    nome: Mapped[str] = mapped_column(String(200), nullable=False)
    papel: Mapped[Papel] = mapped_column(pg_enum(Papel, "papel_usuario"), nullable=False)
    telefone_whatsapp: Mapped[str | None] = mapped_column(String(15), unique=True)
    slack_user_id: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(320))
    status: Mapped[StatusUsuario] = mapped_column(
        pg_enum(StatusUsuario, "status_usuario"), nullable=False, default=StatusUsuario.ATIVO
    )
    gestor_responsavel_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # Resumo da manhã: liga/desliga e hora local (Brasília) em que chega.
    resumo_ativo: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    resumo_hora: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=8, server_default=text("8")
    )
