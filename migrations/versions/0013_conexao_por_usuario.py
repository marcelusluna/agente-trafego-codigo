"""Conexão por usuário (cada gestor conecta o próprio Facebook) e links de conexão.

A conexão existente de cada organização passa para o admin mais antigo dela.

Revision ID: 0013
Revises: 0012
"""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conexoes", sa.Column("usuario_id", sa.UUID(), nullable=True))
    op.execute(
        """
        UPDATE conexoes c SET usuario_id = (
            SELECT u.id FROM usuarios u
            WHERE u.organizacao_id = c.organizacao_id
            ORDER BY (u.papel = 'admin') DESC, u.criado_em
            LIMIT 1
        )
        """
    )
    op.execute("DELETE FROM conexoes WHERE usuario_id IS NULL")
    op.alter_column("conexoes", "usuario_id", nullable=False)
    op.drop_constraint("uq_conexoes_organizacao_id", "conexoes", type_="unique")
    op.create_unique_constraint(
        "uq_conexoes_usuario_id_plataforma", "conexoes", ["usuario_id", "plataforma"]
    )
    op.create_unique_constraint(
        "uq_conexoes_organizacao_id_id", "conexoes", ["organizacao_id", "id"]
    )
    op.create_foreign_key(
        "fk_conexoes_usuario", "conexoes", "usuarios",
        ["organizacao_id", "usuario_id"], ["organizacao_id", "id"], ondelete="CASCADE",
    )  # fmt: skip
    op.create_index(op.f("ix_conexoes_usuario_id"), "conexoes", ["usuario_id"])

    op.create_table(
        "acessos_conta",
        sa.Column("usuario_id", sa.UUID(), nullable=False),
        sa.Column("conta_id", sa.UUID(), nullable=False),
        sa.Column("conexao_id", sa.UUID(), nullable=False),
        sa.Column("visto_em", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                  nullable=False),
        sa.Column("organizacao_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["organizacao_id", "usuario_id"],
                                ["usuarios.organizacao_id", "usuarios.id"],
                                name="fk_acessos_conta_usuario", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organizacao_id", "conta_id"],
                                ["contas_anuncio.organizacao_id", "contas_anuncio.id"],
                                name="fk_acessos_conta_conta", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organizacao_id", "conexao_id"],
                                ["conexoes.organizacao_id", "conexoes.id"],
                                name="fk_acessos_conta_conexao", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organizacao_id"], ["organizacoes.id"],
                                name=op.f("fk_acessos_conta_organizacao_id_organizacoes"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("usuario_id", "conta_id", name=op.f("pk_acessos_conta")),
    )  # fmt: skip
    op.create_index(op.f("ix_acessos_conta_organizacao_id"), "acessos_conta", ["organizacao_id"])
    # Quem já tinha a conexão da organização enxerga as contas já importadas.
    op.execute(
        """
        INSERT INTO acessos_conta (usuario_id, conta_id, conexao_id, organizacao_id)
        SELECT c.usuario_id, ca.id, c.id, c.organizacao_id
        FROM conexoes c JOIN contas_anuncio ca ON ca.organizacao_id = c.organizacao_id
        """
    )

    op.create_table(
        "links_conexao",
        sa.Column("usuario_id", sa.UUID(), nullable=False),
        sa.Column("segredo_hash", sa.String(length=64), nullable=False),
        sa.Column("expira_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("usado_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("organizacao_id", sa.UUID(), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                  nullable=False),
        sa.ForeignKeyConstraint(["organizacao_id", "usuario_id"],
                                ["usuarios.organizacao_id", "usuarios.id"],
                                name="fk_links_conexao_usuario", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organizacao_id"], ["organizacoes.id"],
                                name=op.f("fk_links_conexao_organizacao_id_organizacoes"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_links_conexao")),
        sa.UniqueConstraint("segredo_hash", name=op.f("uq_links_conexao_segredo_hash")),
    )  # fmt: skip
    op.create_index(op.f("ix_links_conexao_organizacao_id"), "links_conexao", ["organizacao_id"])
    op.create_index(op.f("ix_links_conexao_usuario_id"), "links_conexao", ["usuario_id"])


def downgrade() -> None:
    op.drop_table("links_conexao")
    op.drop_table("acessos_conta")
    op.drop_index(op.f("ix_conexoes_usuario_id"), table_name="conexoes")
    op.drop_constraint("fk_conexoes_usuario", "conexoes", type_="foreignkey")
    op.drop_constraint("uq_conexoes_organizacao_id_id", "conexoes", type_="unique")
    op.drop_constraint("uq_conexoes_usuario_id_plataforma", "conexoes", type_="unique")
    # Volta a uma conexão por organização: fica a mais recente.
    op.execute(
        """
        DELETE FROM conexoes c USING conexoes d
        WHERE c.organizacao_id = d.organizacao_id AND c.plataforma = d.plataforma
          AND c.atualizado_em < d.atualizado_em
        """
    )
    op.create_unique_constraint(
        "uq_conexoes_organizacao_id", "conexoes", ["organizacao_id", "plataforma"]
    )
    op.drop_column("conexoes", "usuario_id")
