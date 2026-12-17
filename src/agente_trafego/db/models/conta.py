import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from agente_trafego.db.base import Base, OrganizacaoScoped, Timestamps, UUIDPk, pg_enum
from agente_trafego.db.models.conexao import Plataforma

DINHEIRO = Numeric(14, 2)
FRACAO = Numeric(6, 4)


class StatusConta(enum.StrEnum):
    """Situação da conta na plataforma. Só `ativa` permite ações (seção 8.6, item 6)."""

    ATIVA = "ativa"
    PAGAMENTO_PENDENTE = "pagamento_pendente"
    EM_ANALISE = "em_analise"
    DESATIVADA = "desativada"
    ENCERRADA = "encerrada"


class MetricaPrincipal(enum.StrEnum):
    CPA = "cpa"
    ROAS = "roas"


class ContaAnuncio(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    """Conta em uma plataforma de anúncio, ligada a um cliente (ARQUITETURA.md, seção 4.1).

    A importação grava todas as contas que a conexão enxerga; `cliente_id` vazio quer
    dizer que a conta ainda não foi vinculada e não é operada. `nivel_autonomia` mora só
    aqui (fonte única); toda mudança fica em `historico_autonomia`. Toda conta nova começa
    no nível 1, copiloto (seção 4.4).
    """

    __tablename__ = "contas_anuncio"
    __table_args__ = (
        UniqueConstraint(
            "organizacao_id",
            "plataforma",
            "conta_externa_id",
            name="uq_contas_anuncio_organizacao_id_plataforma_conta_externa_id",
        ),
        UniqueConstraint("organizacao_id", "id", name="uq_contas_anuncio_organizacao_id_id"),
        ForeignKeyConstraint(
            ["organizacao_id", "cliente_id"],
            ["clientes.organizacao_id", "clientes.id"],
            name="fk_contas_anuncio_cliente",
            ondelete="RESTRICT",
        ),
        CheckConstraint("nivel_autonomia BETWEEN 1 AND 3", name="nivel_autonomia_valido"),
    )

    cliente_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    plataforma: Mapped[Plataforma] = mapped_column(
        pg_enum(Plataforma, "plataforma"), nullable=False
    )
    conta_externa_id: Mapped[str] = mapped_column(String(64), nullable=False)
    nome: Mapped[str] = mapped_column(String(200), nullable=False)
    moeda: Mapped[str] = mapped_column(String(3), nullable=False)
    fuso: Mapped[str] = mapped_column(String(64), nullable=False)
    nivel_autonomia: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=1, server_default="1"
    )
    status: Mapped[StatusConta] = mapped_column(
        pg_enum(StatusConta, "status_conta"), nullable=False
    )
    # Saldo pré-pago, limite de gasto e motivo de desativação, lidos na coleta (saude.py).
    saude: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Verba e meta do mês informadas pelo gestor (ritmo.py). A IA pergunta uma vez só.
    verba_mensal: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    meta_resultados_mes: Mapped[int | None] = mapped_column(Integer)
    verba_definida_por_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    verba_definida_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verba_perguntada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Objetivo principal da conta, dito pelo gestor (relatorio.py): conversas, cadastros,
    # vendas, perfil ou trafego. Define os números do relatório diário. Perguntado uma vez.
    objetivo: Mapped[str | None] = mapped_column(String(20))
    objetivo_perguntado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Seguidores do perfil do Instagram da conta, lidos na coleta: {"data", "total",
    # "perfil", "usuario", "anterior": {"data", "total"}}. A diferença dá os novos do dia.
    seguidores: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class RegraConta(OrganizacaoScoped, Timestamps, Base):
    """Uma versão das regras numéricas de uma conta (ARQUITETURA.md, seções 8.2 e 14).

    Nunca é alterada: cada mudança grava uma versão nova, e a vigente é a de maior
    `versao`. Isso deixa auditável quem mudou cada limite e quando. O nível de autonomia
    não fica aqui (mora em `contas_anuncio`); o modelo `RegrasConta` do motor de decisão
    junta os dois.
    """

    __tablename__ = "regras_conta"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organizacao_id", "conta_id"],
            ["contas_anuncio.organizacao_id", "contas_anuncio.id"],
            name="fk_regras_conta_conta",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organizacao_id", "criado_por_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_regras_conta_criado_por",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(metrica_principal = 'cpa' AND alvo_cpa IS NOT NULL)"
            " OR (metrica_principal = 'roas' AND alvo_roas IS NOT NULL)",
            name="alvo_da_metrica_principal",
        ),
        CheckConstraint(
            "teto_orcamento_diario > 0 AND teto_orcamento_mensal >= teto_orcamento_diario"
            " AND gasto_minimo_para_julgar > 0 AND multiplo_cpa_fadiga > 1"
            " AND intervalo_min_entre_ajustes_h >= 0",
            name="valores_positivos",
        ),
        CheckConstraint(
            "aumento_max_24h > 0 AND aumento_max_24h <= 1"
            " AND reducao_max_24h > 0 AND reducao_max_24h <= 1"
            " AND tolerancia_acima_alvo >= 0 AND tolerancia_acima_alvo <= 1",
            name="fracoes_validas",
        ),
    )

    conta_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    versao: Mapped[int] = mapped_column(Integer, primary_key=True)
    criado_por_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    metrica_principal: Mapped[MetricaPrincipal] = mapped_column(
        pg_enum(MetricaPrincipal, "metrica_principal"), nullable=False
    )
    alvo_cpa: Mapped[Decimal | None] = mapped_column(DINHEIRO)
    alvo_roas: Mapped[Decimal | None] = mapped_column(FRACAO)
    teto_orcamento_diario: Mapped[Decimal] = mapped_column(DINHEIRO, nullable=False)
    teto_orcamento_mensal: Mapped[Decimal] = mapped_column(DINHEIRO, nullable=False)
    aumento_max_24h: Mapped[Decimal] = mapped_column(FRACAO, nullable=False)
    reducao_max_24h: Mapped[Decimal] = mapped_column(FRACAO, nullable=False)
    gasto_minimo_para_julgar: Mapped[Decimal] = mapped_column(DINHEIRO, nullable=False)
    multiplo_cpa_fadiga: Mapped[Decimal] = mapped_column(
        Numeric(6, 2), nullable=False, default=Decimal("2.0"), server_default="2.0"
    )
    intervalo_min_entre_ajustes_h: Mapped[int] = mapped_column(Integer, nullable=False)
    evento_conversao: Mapped[str | None] = mapped_column(String(100))
    tolerancia_acima_alvo: Mapped[Decimal] = mapped_column(
        FRACAO, nullable=False, default=Decimal(0), server_default="0"
    )
    # Por que esta versão existe (ex.: ajuste proposto pela IA e confirmado pelo gestor).
    motivo: Mapped[str | None] = mapped_column(Text)


class HistoricoAutonomia(UUIDPk, OrganizacaoScoped, Timestamps, Base):
    """Registro de cada mudança do nível de autonomia de uma conta (seção 4.4).

    A promoção é decisão humana (coordenador ou admin) e precisa ser auditável: quem
    mudou, quando (`criado_em`), de qual nível para qual e por quê.
    """

    __tablename__ = "historico_autonomia"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organizacao_id", "conta_id"],
            ["contas_anuncio.organizacao_id", "contas_anuncio.id"],
            name="fk_historico_autonomia_conta",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organizacao_id", "alterado_por_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_historico_autonomia_alterado_por",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "nivel_anterior BETWEEN 1 AND 3 AND nivel_novo BETWEEN 1 AND 3"
            " AND nivel_anterior <> nivel_novo",
            name="niveis_validos",
        ),
        CheckConstraint("length(btrim(motivo)) > 0", name="motivo_obrigatorio"),
    )

    conta_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    nivel_anterior: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    nivel_novo: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    alterado_por_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    motivo: Mapped[str] = mapped_column(Text, nullable=False)
