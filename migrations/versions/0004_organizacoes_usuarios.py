"""organizacoes e usuarios (etapa 0 do ARQUITETURA.md)

`tenants` vira `organizacoes`. O telefone e o e-mail que estavam no tenant passam
para um usuário `admin` da organização. `tenant_id` vira `organizacao_id` em todas
as tabelas, e `mensagens_whatsapp` ganha `usuario_id`.

O downgrade devolve a cada organização o telefone e o e-mail do usuário mais antigo
com telefone; os demais usuários se perdem. Organização sem nenhum usuário com
telefone impede o downgrade (o tenant antigo exigia telefone).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-09

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PAPEIS = ("admin", "coordenador", "gestor", "assistente")
STATUS_USUARIO = ("ativo", "inativo")


def _renomear_escopo(tabela: str, de: str, para: str, tabela_pai_de: str, tabela_pai_para: str):
    """Renomeia a coluna de escopo, a FK e o índice de uma tabela."""
    op.alter_column(tabela, f"{de}_id", new_column_name=f"{para}_id")
    op.execute(
        f"ALTER TABLE {tabela} RENAME CONSTRAINT fk_{tabela}_{de}_id_{tabela_pai_de} "
        f"TO fk_{tabela}_{para}_id_{tabela_pai_para}"
    )
    op.execute(f"ALTER INDEX ix_{tabela}_{de}_id RENAME TO ix_{tabela}_{para}_id")


def upgrade() -> None:
    # 1. tenants -> organizacoes
    op.rename_table("tenants", "organizacoes")
    op.execute("ALTER TABLE organizacoes RENAME CONSTRAINT pk_tenants TO pk_organizacoes")
    op.execute("ALTER TYPE plano_tenant RENAME TO plano_organizacao")
    op.execute("ALTER TYPE status_tenant RENAME TO status_organizacao")
    op.add_column(
        "organizacoes",
        sa.Column(
            "configuracoes",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )

    # 2. usuarios
    op.create_table(
        "usuarios",
        sa.Column("nome", sa.String(length=200), nullable=False),
        sa.Column("papel", sa.Enum(*PAPEIS, name="papel_usuario"), nullable=False),
        sa.Column("telefone_whatsapp", sa.String(length=15), nullable=True),
        sa.Column("slack_user_id", sa.String(length=32), nullable=True),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("status", sa.Enum(*STATUS_USUARIO, name="status_usuario"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("organizacao_id", sa.UUID(), nullable=False),
        sa.Column(
            "criado_em", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "telefone_whatsapp ~ '^[0-9]{10,15}$'", name=op.f("ck_usuarios_telefone_e164")
        ),
        sa.ForeignKeyConstraint(
            ["organizacao_id"],
            ["organizacoes.id"],
            name=op.f("fk_usuarios_organizacao_id_organizacoes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usuarios")),
        sa.UniqueConstraint(
            "organizacao_id", "slack_user_id", name="uq_usuarios_organizacao_id_slack_user_id"
        ),
        sa.UniqueConstraint("telefone_whatsapp", name=op.f("uq_usuarios_telefone_whatsapp")),
    )
    op.create_index(
        op.f("ix_usuarios_organizacao_id"), "usuarios", ["organizacao_id"], unique=False
    )

    # 3. cada tenant existente vira um admin da própria organização
    op.execute(
        """
        INSERT INTO usuarios (id, organizacao_id, nome, papel, telefone_whatsapp, email,
                              status, criado_em)
        SELECT gen_random_uuid(), id, nome, 'admin', telefone_whatsapp, email, 'ativo', criado_em
        FROM organizacoes
        """
    )
    op.drop_constraint(op.f("ck_tenants_telefone_e164"), "organizacoes", type_="check")
    op.drop_constraint(op.f("uq_tenants_telefone_whatsapp"), "organizacoes", type_="unique")
    op.drop_column("organizacoes", "telefone_whatsapp")
    op.drop_column("organizacoes", "email")

    # 4. mensagens_whatsapp: organizacao_id + usuario_id
    _renomear_escopo("mensagens_whatsapp", "tenant", "organizacao", "tenants", "organizacoes")
    op.add_column("mensagens_whatsapp", sa.Column("usuario_id", sa.UUID(), nullable=True))
    # Neste ponto cada organização tem exatamente um usuário (o admin migrado).
    op.execute(
        """
        UPDATE mensagens_whatsapp m SET usuario_id = u.id
        FROM usuarios u WHERE u.organizacao_id = m.organizacao_id
        """
    )
    op.alter_column("mensagens_whatsapp", "usuario_id", nullable=False)
    op.create_foreign_key(
        op.f("fk_mensagens_whatsapp_usuario_id_usuarios"),
        "mensagens_whatsapp",
        "usuarios",
        ["usuario_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(op.f("ix_mensagens_whatsapp_usuario_id"), "mensagens_whatsapp", ["usuario_id"])

    # 5. conexoes
    _renomear_escopo("conexoes", "tenant", "organizacao", "tenants", "organizacoes")
    op.execute(
        "ALTER TABLE conexoes RENAME CONSTRAINT uq_conexoes_tenant_id TO uq_conexoes_organizacao_id"
    )


def downgrade() -> None:
    # 5. conexoes
    op.execute(
        "ALTER TABLE conexoes RENAME CONSTRAINT uq_conexoes_organizacao_id TO uq_conexoes_tenant_id"
    )
    _renomear_escopo("conexoes", "organizacao", "tenant", "organizacoes", "tenants")

    # 4. mensagens_whatsapp
    op.drop_index(op.f("ix_mensagens_whatsapp_usuario_id"), table_name="mensagens_whatsapp")
    op.drop_constraint(
        op.f("fk_mensagens_whatsapp_usuario_id_usuarios"), "mensagens_whatsapp", type_="foreignkey"
    )
    op.drop_column("mensagens_whatsapp", "usuario_id")
    _renomear_escopo("mensagens_whatsapp", "organizacao", "tenant", "organizacoes", "tenants")

    # 3. telefone e e-mail voltam do usuário mais antigo com telefone
    op.add_column("organizacoes", sa.Column("email", sa.String(length=320), nullable=True))
    op.add_column(
        "organizacoes", sa.Column("telefone_whatsapp", sa.String(length=15), nullable=True)
    )
    op.execute(
        """
        UPDATE organizacoes o SET telefone_whatsapp = u.telefone_whatsapp, email = u.email
        FROM (
            SELECT DISTINCT ON (organizacao_id) organizacao_id, telefone_whatsapp, email
            FROM usuarios WHERE telefone_whatsapp IS NOT NULL
            ORDER BY organizacao_id, criado_em, id
        ) u
        WHERE u.organizacao_id = o.id
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM organizacoes WHERE telefone_whatsapp IS NULL) THEN
                RAISE EXCEPTION 'downgrade impossível: organização sem usuário com telefone';
            END IF;
        END $$
        """
    )
    op.alter_column("organizacoes", "telefone_whatsapp", nullable=False)
    op.create_unique_constraint(
        op.f("uq_tenants_telefone_whatsapp"), "organizacoes", ["telefone_whatsapp"]
    )
    op.create_check_constraint(
        op.f("ck_tenants_telefone_e164"), "organizacoes", "telefone_whatsapp ~ '^[0-9]{10,15}$'"
    )

    # 2. usuarios
    op.drop_index(op.f("ix_usuarios_organizacao_id"), table_name="usuarios")
    op.drop_table("usuarios")
    sa.Enum(name="status_usuario").drop(op.get_bind(), checkfirst=True)
    sa.Enum(name="papel_usuario").drop(op.get_bind(), checkfirst=True)

    # 1. organizacoes -> tenants
    op.drop_column("organizacoes", "configuracoes")
    op.execute("ALTER TYPE status_organizacao RENAME TO status_tenant")
    op.execute("ALTER TYPE plano_organizacao RENAME TO plano_tenant")
    op.execute("ALTER TABLE organizacoes RENAME CONSTRAINT pk_organizacoes TO pk_tenants")
    op.rename_table("organizacoes", "tenants")
