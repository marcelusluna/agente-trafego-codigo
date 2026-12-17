"""Saúde da conta: saldo pré-pago, limite de gasto e motivo de desativação.

Revision ID: 0019
Revises: 0018
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("contas_anuncio", sa.Column("saude", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("contas_anuncio", "saude")
