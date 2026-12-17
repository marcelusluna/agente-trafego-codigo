"""Quebras do resultado por idade e gênero, posicionamento, região e horário.

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "metricas_segmentadas",
        sa.Column("conta_id", sa.UUID(), nullable=False),
        sa.Column("campanha_externo_id", sa.String(length=64), nullable=False),
        sa.Column("dimensao", sa.String(length=32), nullable=False),
        sa.Column("valor", sa.String(length=200), nullable=False),
        sa.Column("inicio", sa.Date(), nullable=False),
        sa.Column("fim", sa.Date(), nullable=False),
        sa.Column("gasto", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("impressoes", sa.BigInteger(), nullable=False),
        sa.Column("cliques_link", sa.BigInteger(), nullable=False),
        sa.Column("resultados", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("indicador", sa.String(length=200), nullable=True),
        sa.Column("organizacao_id", sa.UUID(), nullable=False),
        sa.Column(
            "atualizado_em",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organizacao_id", "conta_id"],
            ["contas_anuncio.organizacao_id", "contas_anuncio.id"],
            name="fk_metricas_segmentadas_conta",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organizacao_id"],
            ["organizacoes.id"],
            name=op.f("fk_metricas_segmentadas_organizacao_id_organizacoes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "conta_id",
            "campanha_externo_id",
            "dimensao",
            "valor",
            name=op.f("pk_metricas_segmentadas"),
        ),
    )
    op.create_index(
        op.f("ix_metricas_segmentadas_organizacao_id"),
        "metricas_segmentadas",
        ["organizacao_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_metricas_segmentadas_organizacao_id"), table_name="metricas_segmentadas")
    op.drop_table("metricas_segmentadas")
