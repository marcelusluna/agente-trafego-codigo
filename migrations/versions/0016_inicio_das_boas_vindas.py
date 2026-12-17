"""Quando as boas-vindas começaram: só o login pelo botão as inicia, e só elas podem ser
retomadas depois de um reinício (a atualização diária de acessos não conta).

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conexoes", sa.Column("boas_vindas_iniciada_em", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("conexoes", "boas_vindas_iniciada_em")
