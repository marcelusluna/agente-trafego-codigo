import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, MetaData, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

# Nomes de constraints estáveis para o Alembic.
NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def pg_enum(e: type[enum.Enum], name: str) -> Enum:
    """Enum do Postgres gravando os valores (minúsculos), não os nomes dos membros."""
    return Enum(e, name=name, values_callable=lambda x: [m.value for m in x])


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class UUIDPk:
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


class Timestamps:
    criado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class OrganizacaoScoped:
    """Mixin obrigatório para toda tabela de dados de negócio (ARQUITETURA.md, seções 2.5 e 12.3).

    Garante a coluna `organizacao_id` indexada e com FK para `organizacoes`.
    Nenhuma consulta pode cruzar dados entre organizações.
    """

    @declared_attr
    def organizacao_id(cls) -> Mapped[uuid.UUID]:
        return mapped_column(
            UUID(as_uuid=True),
            ForeignKey("organizacoes.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
