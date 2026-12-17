"""Mídia recebida pelo WhatsApp: id e tipo do arquivo, para subir lotes de criativos.

Revision ID: 0020
Revises: 0019
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mensagens_whatsapp", sa.Column("midia", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("mensagens_whatsapp", "midia")
