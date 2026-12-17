"""O que o gestor ensina à IA (ARQUITETURA.md, seções 10.1 e 10.4).

Três tabelas, sempre com quem disse e quando:
- `fatos_cliente`: ensinamentos (contexto, proteção, correção, preferência), por conta ou
  por cliente, com validade opcional. Nada é apagado: remover desativa, e um ensinamento
  que corrige outro aponta para ele em `substitui_id`.
- `opinioes_gestor`: o que o gestor achou de cada sugestão (concorda, discorda, ajusta),
  com o motivo. É daqui que sai o ciclo de aprendizado.
- `vendas_informadas`: vendas que o gestor conta, para medir custo por venda antes de
  existir integração com CRM.
"""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from agente_trafego.db.base import Base, OrganizacaoScoped, Timestamps, UUIDPk, pg_enum


class TipoFato(enum.StrEnum):
    CONTEXTO = "contexto"  # "cliente em promoção até dia 15"
    PROTECAO = "protecao"  # "não mexe nesse anúncio": o motor não age no objeto
    CORRECAO = "correcao"  # "esse resultado não é venda"
    PREFERENCIA = "preferencia"  # "prefiro cortar verba só acima de 20% do alvo"


class DecisaoGestor(enum.StrEnum):
    CONCORDA = "concorda"
    DISCORDA = "discorda"
    AJUSTA = "ajusta"


def _fk_conta(tabela: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["organizacao_id", "conta_id"],
        ["contas_anuncio.organizacao_id", "contas_anuncio.id"],
        name=f"fk_{tabela}_conta",
        ondelete="CASCADE",
    )


def _fk_usuario(tabela: str, coluna: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["organizacao_id", coluna],
        ["usuarios.organizacao_id", "usuarios.id"],
        name=f"fk_{tabela}_{coluna}",
        ondelete="RESTRICT",
    )


def _fk_cliente(tabela: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["organizacao_id", "cliente_id"],
        ["clientes.organizacao_id", "clientes.id"],
        name=f"fk_{tabela}_cliente",
        ondelete="CASCADE",
    )


class FatoCliente(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    __tablename__ = "fatos_cliente"
    __table_args__ = (
        _fk_conta("fatos_cliente"),
        _fk_cliente("fatos_cliente"),
        _fk_usuario("fatos_cliente", "criado_por_id"),
        CheckConstraint("cliente_id IS NOT NULL OR conta_id IS NOT NULL", name="tem_alvo"),
        CheckConstraint("length(btrim(texto)) > 0", name="texto_obrigatorio"),
        CheckConstraint(
            "tipo <> 'protecao' OR objeto_externo_id IS NOT NULL", name="protecao_tem_objeto"
        ),
    )

    cliente_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    conta_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    objeto_externo_id: Mapped[str | None] = mapped_column(String(64))
    tipo: Mapped[TipoFato] = mapped_column(pg_enum(TipoFato, "tipo_fato"), nullable=False)
    texto: Mapped[str] = mapped_column(Text, nullable=False)
    valido_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    criado_por_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    canal: Mapped[str] = mapped_column(String(20), nullable=False, server_default="script")
    substitui_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ativo: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))


class OpiniaoGestor(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    __tablename__ = "opinioes_gestor"
    __table_args__ = (
        _fk_conta("opinioes_gestor"),
        _fk_usuario("opinioes_gestor", "usuario_id"),
        CheckConstraint("length(btrim(motivo)) > 0", name="motivo_obrigatorio"),
    )

    conta_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    usuario_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # pausar, aumentar_orcamento, reduzir_orcamento, pedido_criativo (memoria.aprendizado).
    tipo_sugestao: Mapped[str] = mapped_column(String(40), nullable=False)
    objeto_externo_id: Mapped[str | None] = mapped_column(String(64))
    sugestao: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    decisao: Mapped[DecisaoGestor] = mapped_column(
        pg_enum(DecisaoGestor, "decisao_gestor"), nullable=False
    )
    motivo: Mapped[str] = mapped_column(Text, nullable=False)


class VendaInformada(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    __tablename__ = "vendas_informadas"
    __table_args__ = (
        _fk_conta("vendas_informadas"),
        _fk_cliente("vendas_informadas"),
        _fk_usuario("vendas_informadas", "informado_por_id"),
        CheckConstraint("cliente_id IS NOT NULL OR conta_id IS NOT NULL", name="tem_alvo"),
        CheckConstraint("quantidade > 0 AND (valor IS NULL OR valor >= 0)", name="valores_validos"),
    )

    cliente_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    conta_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    campanha_externo_id: Mapped[str | None] = mapped_column(String(64))
    quantidade: Mapped[int] = mapped_column(Integer, nullable=False)
    valor: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    data: Mapped[date] = mapped_column(Date, nullable=False)
    informado_por_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
