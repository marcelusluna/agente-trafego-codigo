"""Dados coletados das plataformas: estrutura, métricas, textos, rastreamento e alterações.

ARQUITETURA.md, seções 11 e 14 (etapa 2). Tudo pertence a uma conta de anúncio da
organização, com FKs compostas por `organizacao_id` (o banco recusa ligar dados de
organizações diferentes). A coleta grava por upsert: rodar de novo atualiza, sem
duplicar.
"""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from agente_trafego.db.base import Base, OrganizacaoScoped, Timestamps, UUIDPk, pg_enum
from agente_trafego.db.models.conta import DINHEIRO


class TipoObjetoAnuncio(enum.StrEnum):
    CAMPANHA = "campanha"
    CONJUNTO = "conjunto"
    ANUNCIO = "anuncio"


def _fk_conta(tabela: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["organizacao_id", "conta_id"],
        ["contas_anuncio.organizacao_id", "contas_anuncio.id"],
        name=f"fk_{tabela}_conta",
        ondelete="CASCADE",
    )


def _fk_objeto(tabela: str, coluna: str = "objeto_id") -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["organizacao_id", coluna],
        ["objetos_anuncio.organizacao_id", "objetos_anuncio.id"],
        name=f"fk_{tabela}_{coluna.removesuffix('_id')}",
        ondelete="CASCADE",
    )


class AtualizadoEm:
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ObjetoAnuncio(UUIDPk, OrganizacaoScoped, Timestamps, AtualizadoEm, Base):
    """Campanha, conjunto ou anúncio de uma conta.

    `status` guarda o status efetivo da plataforma em minúsculas (ex.: `campaign_paused`).
    `detalhes` guarda objetivo, evento de otimização, janela de atribuição, público e URL
    de destino (seção 11.1, item 7). `pai_id` liga anúncio a conjunto e conjunto a
    campanha.
    """

    __tablename__ = "objetos_anuncio"
    __table_args__ = (
        UniqueConstraint("conta_id", "externo_id", name="uq_objetos_anuncio_conta_id_externo_id"),
        UniqueConstraint("organizacao_id", "id", name="uq_objetos_anuncio_organizacao_id_id"),
        _fk_conta("objetos_anuncio"),
        _fk_objeto("objetos_anuncio", "pai_id"),
    )

    conta_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    tipo: Mapped[TipoObjetoAnuncio] = mapped_column(
        pg_enum(TipoObjetoAnuncio, "tipo_objeto_anuncio"), nullable=False
    )
    externo_id: Mapped[str] = mapped_column(String(64), nullable=False)
    pai_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    nome: Mapped[str] = mapped_column(String(400), nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    orcamento: Mapped[Decimal | None] = mapped_column(DINHEIRO)
    detalhes: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default="{}", default=dict
    )


class MetricaDiaria(OrganizacaoScoped, AtualizadoEm, Base):
    """Métricas de um anúncio em um dia (única por objeto e data, seção 11.2).

    Os dias recentes são regravados a cada coleta porque a Meta ainda ajusta as
    conversões pela janela de atribuição.
    """

    __tablename__ = "metricas_diarias"
    __table_args__ = (_fk_objeto("metricas_diarias"),)

    objeto_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    data: Mapped[date] = mapped_column(Date, primary_key=True)
    gasto: Mapped[Decimal] = mapped_column(DINHEIRO, nullable=False)
    impressoes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    alcance: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cliques: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cliques_link: Mapped[int] = mapped_column(BigInteger, nullable=False)
    conversoes: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    receita: Mapped[Decimal] = mapped_column(DINHEIRO, nullable=False)
    acoes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")


class CriativoAnuncio(OrganizacaoScoped, AtualizadoEm, Base):
    """Textos e mídia do criativo de um anúncio (um por anúncio)."""

    __tablename__ = "criativos_anuncio"
    __table_args__ = (_fk_objeto("criativos_anuncio"),)

    objeto_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    criativo_externo_id: Mapped[str | None] = mapped_column(String(64))
    texto_principal: Mapped[str | None] = mapped_column(Text)
    titulo: Mapped[str | None] = mapped_column(Text)
    descricao: Mapped[str | None] = mapped_column(Text)
    chamada: Mapped[str | None] = mapped_column(String(64))
    tipo_midia: Mapped[str | None] = mapped_column(String(32))
    midia_ref: Mapped[str | None] = mapped_column(Text)


class SinalRastreamento(OrganizacaoScoped, AtualizadoEm, Base):
    """Eventos de um pixel/conjunto de dados por dia, evento e origem."""

    __tablename__ = "sinais_rastreamento"
    __table_args__ = (_fk_conta("sinais_rastreamento"),)

    conta_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    data: Mapped[date] = mapped_column(Date, primary_key=True)
    pixel_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    evento: Mapped[str] = mapped_column(String(100), primary_key=True)
    origem: Mapped[str] = mapped_column(String(32), primary_key=True)
    quantidade: Mapped[int] = mapped_column(BigInteger, nullable=False)
    qualidade_correspondencia: Mapped[Decimal | None] = mapped_column(Numeric(4, 1))


class MetricaSegmentada(OrganizacaoScoped, AtualizadoEm, Base):
    """Resultado de uma campanha num período, quebrado por idade e gênero, posicionamento,
    região ou horário. É uma fotografia: cada coleta substitui a anterior da conta."""

    __tablename__ = "metricas_segmentadas"
    __table_args__ = (_fk_conta("metricas_segmentadas"),)

    conta_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    campanha_externo_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    dimensao: Mapped[str] = mapped_column(String(32), primary_key=True)
    valor: Mapped[str] = mapped_column(String(200), primary_key=True)
    inicio: Mapped[date] = mapped_column(Date, nullable=False)
    fim: Mapped[date] = mapped_column(Date, nullable=False)
    gasto: Mapped[Decimal] = mapped_column(DINHEIRO, nullable=False)
    impressoes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cliques_link: Mapped[int] = mapped_column(BigInteger, nullable=False)
    resultados: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    indicador: Mapped[str | None] = mapped_column(String(200))


class AlteracaoConta(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    """Entrada do histórico de atividades da conta: quem mudou o quê e quando.

    Base da Revisão do trabalho do gestor e do aviso de alterações feitas por terceiros
    (seção 7.12). `detalhe` guarda o app que fez a mudança (ex.: Gerenciador de
    Anúncios, apps conectados) e os valores antes/depois quando a Meta informa.
    """

    __tablename__ = "alteracoes_conta"
    __table_args__ = (
        UniqueConstraint("conta_id", "externo_id", name="uq_alteracoes_conta_conta_id_externo_id"),
        _fk_conta("alteracoes_conta"),
    )

    conta_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    externo_id: Mapped[str] = mapped_column(String(64), nullable=False)
    autor: Mapped[str | None] = mapped_column(String(200))
    tipo: Mapped[str] = mapped_column(String(100), nullable=False)
    detalhe: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    ocorrida_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
