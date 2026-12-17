"""Registro das ações executadas na Meta (auditoria e proteção contra execução dupla).

Revision ID: 0017
Revises: 0016
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

STATUS = ("em_andamento", "ok", "parcial", "falhou", "divergente", "bloqueada")


def upgrade() -> None:
    status = postgresql.ENUM(*STATUS, name="status_acao", create_type=False)
    status.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "acoes_executadas",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("organizacao_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chave_idempotencia", sa.String(80), nullable=False),
        sa.Column("conta_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tipo", sa.String(40), nullable=False),
        sa.Column("origem", sa.String(20), nullable=False),
        sa.Column("pedido_por", postgresql.UUID(as_uuid=True)),
        sa.Column("objeto_externo_id", sa.String(64)),
        sa.Column("pedido", postgresql.JSONB(), nullable=False),
        sa.Column("estado_antes", postgresql.JSONB()),
        sa.Column("estado_depois", postgresql.JSONB()),
        sa.Column("status", status, nullable=False),
        sa.Column("erro", sa.Text()),
        sa.Column("executada_em", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("criado_em", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.ForeignKeyConstraint(["organizacao_id"], ["organizacoes.id"],
                                name="fk_acoes_executadas_organizacao_id_organizacoes",
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organizacao_id", "conta_id"],
                                ["contas_anuncio.organizacao_id", "contas_anuncio.id"],
                                name="fk_acoes_executadas_conta", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organizacao_id", "pedido_por"],
                                ["usuarios.organizacao_id", "usuarios.id"],
                                name="fk_acoes_executadas_usuario", ondelete="SET NULL"),
        sa.UniqueConstraint("chave_idempotencia", name="uq_acoes_executadas_chave_idempotencia"),
    )  # fmt: skip
    op.create_index("ix_acoes_executadas_organizacao_id", "acoes_executadas", ["organizacao_id"])
    op.create_index("ix_acoes_executadas_conta_id", "acoes_executadas", ["conta_id"])


def downgrade() -> None:
    op.drop_table("acoes_executadas")
    postgresql.ENUM(name="status_acao").drop(op.get_bind(), checkfirst=True)
