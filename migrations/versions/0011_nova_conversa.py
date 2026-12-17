"""Nova conversa: marco a partir do qual o histórico volta a contar.

Revision ID: 0011
Revises: 0010
"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversas", sa.Column("historico_desde", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("conversas", "historico_desde")
