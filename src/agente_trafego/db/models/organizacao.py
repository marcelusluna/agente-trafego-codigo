import enum
from typing import Any

from sqlalchemy import String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agente_trafego.db.base import Base, Timestamps, UUIDPk, pg_enum


class PlanoOrganizacao(enum.StrEnum):
    PILOTO = "piloto"
    BASICO = "basico"
    PRO = "pro"


class StatusOrganizacao(enum.StrEnum):
    ATIVO = "ativo"
    SUSPENSO = "suspenso"
    CANCELADO = "cancelado"


class Organizacao(UUIDPk, Timestamps, Base):
    """Agência ou empresa que contrata a plataforma (ARQUITETURA.md, seção 4.1).

    É a unidade de isolamento de dados: toda outra tabela de negócio carrega
    `organizacao_id` (mixin `OrganizacaoScoped`). As pessoas ficam em `usuarios`.
    """

    __tablename__ = "organizacoes"

    nome: Mapped[str] = mapped_column(String(200), nullable=False)
    plano: Mapped[PlanoOrganizacao] = mapped_column(
        pg_enum(PlanoOrganizacao, "plano_organizacao"),
        nullable=False,
        default=PlanoOrganizacao.PILOTO,
    )
    status: Mapped[StatusOrganizacao] = mapped_column(
        pg_enum(StatusOrganizacao, "status_organizacao"),
        nullable=False,
        default=StatusOrganizacao.ATIVO,
    )
    # Ajustes por organização (pesos da fila, prazos de proposta etc., seções 8.7 e 9.2).
    configuracoes: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
