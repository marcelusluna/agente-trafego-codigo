"""Verba do mês e meta de resultados de cada conta, para o ritmo do mês no resumo da manhã.

Revision ID: 0021
Revises: 0020
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("contas_anuncio", sa.Column("verba_mensal", sa.Numeric(14, 2), nullable=True))
    op.add_column("contas_anuncio", sa.Column("meta_resultados_mes", sa.Integer(), nullable=True))
    op.add_column(
        "contas_anuncio",
        sa.Column("verba_definida_por_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "contas_anuncio", sa.Column("verba_definida_em", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "contas_anuncio",
        sa.Column("verba_perguntada_em", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "verba_e_meta_positivas",
        "contas_anuncio",
        "(verba_mensal IS NULL OR verba_mensal > 0)"
        " AND (meta_resultados_mes IS NULL OR meta_resultados_mes > 0)",
    )


def downgrade() -> None:
    op.drop_constraint("verba_e_meta_positivas", "contas_anuncio", type_="check")
    for c in ("verba_perguntada_em", "verba_definida_em", "verba_definida_por_id",
              "meta_resultados_mes", "verba_mensal"):  # fmt: skip
        op.drop_column("contas_anuncio", c)
