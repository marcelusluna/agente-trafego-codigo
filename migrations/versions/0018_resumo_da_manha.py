"""Resumo da manhã: preferência do gestor e registro do que foi apontado por dia.

Revision ID: 0018
Revises: 0017
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("usuarios", sa.Column("resumo_ativo", sa.Boolean(), nullable=False,
                                        server_default=sa.text("true")))  # fmt: skip
    op.add_column("usuarios", sa.Column("resumo_hora", sa.SmallInteger(), nullable=False,
                                        server_default=sa.text("8")))  # fmt: skip
    op.create_table(
        "resumos_diarios",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("organizacao_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("usuario_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("data", sa.Date(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("itens", postgresql.JSONB(), nullable=False),
        sa.Column("vistos", postgresql.JSONB(), nullable=False),
        sa.Column("enviado_em", sa.DateTime(timezone=True)),
        sa.Column("criado_em", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(["organizacao_id"], ["organizacoes.id"],
                                name="fk_resumos_diarios_organizacao_id_organizacoes",
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organizacao_id", "usuario_id"],
                                ["usuarios.organizacao_id", "usuarios.id"],
                                name="fk_resumos_diarios_usuario", ondelete="CASCADE"),
        sa.UniqueConstraint("usuario_id", "data", name="uq_resumos_diarios_usuario_data"),
    )  # fmt: skip
    op.create_index("ix_resumos_diarios_organizacao_id", "resumos_diarios", ["organizacao_id"])


def downgrade() -> None:
    op.drop_table("resumos_diarios")
    op.drop_column("usuarios", "resumo_hora")
    op.drop_column("usuarios", "resumo_ativo")
