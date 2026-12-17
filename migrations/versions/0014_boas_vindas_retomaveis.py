"""Marca quando as boas-vindas depois da conexão terminaram, para retomar se o servidor
reiniciar no meio da primeira coleta.

Conexões com mais de 2 horas ficam marcadas como entregues.

Revision ID: 0014
Revises: 0013
"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conexoes", sa.Column("boas_vindas_em", sa.DateTime(timezone=True)))
    op.execute(
        "UPDATE conexoes SET boas_vindas_em = now() "
        "WHERE atualizado_em < now() - interval '2 hours'"
    )


def downgrade() -> None:
    op.drop_column("conexoes", "boas_vindas_em")
