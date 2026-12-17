"""Time da agência: convite do dono para o gestor e resumo semanal do time.

Revision ID: 0023
Revises: 0022
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "convites_time",
        sa.Column("convidado_por_id", sa.UUID(), nullable=False),
        sa.Column("telefone", sa.String(length=15), nullable=False),
        sa.Column("nome", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("expira_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("mostrado_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("respondido_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("organizacao_id", sa.UUID(), nullable=False),
        sa.Column(
            "criado_em", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["organizacao_id", "convidado_por_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_convites_time_convidado_por",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organizacao_id"],
            ["organizacoes.id"],
            name=op.f("fk_convites_time_organizacao_id_organizacoes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_convites_time")),
    )
    op.create_index(
        op.f("ix_convites_time_organizacao_id"), "convites_time", ["organizacao_id"], unique=False
    )
    op.create_index(op.f("ix_convites_time_telefone"), "convites_time", ["telefone"], unique=False)
    op.create_table(
        "resumos_semanais",
        sa.Column("usuario_id", sa.UUID(), nullable=False),
        sa.Column("semana", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("textos", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("enviado_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("organizacao_id", sa.UUID(), nullable=False),
        sa.Column(
            "criado_em", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["organizacao_id", "usuario_id"],
            ["usuarios.organizacao_id", "usuarios.id"],
            name="fk_resumos_semanais_usuario",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organizacao_id"],
            ["organizacoes.id"],
            name=op.f("fk_resumos_semanais_organizacao_id_organizacoes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_resumos_semanais")),
        sa.UniqueConstraint("usuario_id", "semana", name="uq_resumos_semanais_usuario_semana"),
    )
    op.create_index(
        op.f("ix_resumos_semanais_organizacao_id"),
        "resumos_semanais",
        ["organizacao_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_resumos_semanais_organizacao_id"), table_name="resumos_semanais")
    op.drop_table("resumos_semanais")
    op.drop_index(op.f("ix_convites_time_telefone"), table_name="convites_time")
    op.drop_index(op.f("ix_convites_time_organizacao_id"), table_name="convites_time")
    op.drop_table("convites_time")
