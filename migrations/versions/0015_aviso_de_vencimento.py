"""Último aviso de vencimento do acesso ao Facebook; ID do usuário na Meta e pedidos de
exclusão de dados (desautorização e exclusão vindas do Facebook).

Revision ID: 0015
Revises: 0014
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conexoes", sa.Column("aviso_vencimento_em", sa.DateTime(timezone=True)))
    op.add_column("conexoes", sa.Column("meta_usuario_id", sa.String(64)))
    op.create_index("ix_conexoes_meta_usuario_id", "conexoes", ["meta_usuario_id"])
    op.create_table(
        "pedidos_exclusao",
        sa.Column("codigo", sa.String(32), primary_key=True),
        sa.Column("meta_usuario_id", sa.String(64), nullable=False),
        sa.Column("conexoes_removidas", sa.Integer(), nullable=False),
        sa.Column(
            "recebido_em", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade() -> None:
    op.drop_table("pedidos_exclusao")
    op.drop_index("ix_conexoes_meta_usuario_id", table_name="conexoes")
    op.drop_column("conexoes", "meta_usuario_id")
    op.drop_column("conexoes", "aviso_vencimento_em")
