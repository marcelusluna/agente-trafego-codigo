"""cansaço de criativo pelo critério da Meta

O motor deixa de usar frequência e queda de CTR para dizer que um criativo cansou e passa
a usar o critério publicado pela Meta: custo por resultado recente 2x (ou mais) o
histórico do próprio anúncio. Saem `frequencia_limite` e `queda_ctr_fadiga`; entra
`multiplo_cpa_fadiga`. Versões de regras existentes recebem o padrão 2,0.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FRACOES_SEM_CTR = (
    "aumento_max_24h > 0 AND aumento_max_24h <= 1"
    " AND reducao_max_24h > 0 AND reducao_max_24h <= 1"
    " AND tolerancia_acima_alvo >= 0 AND tolerancia_acima_alvo <= 1"
)
FRACOES_COM_CTR = (
    "aumento_max_24h > 0 AND aumento_max_24h <= 1"
    " AND reducao_max_24h > 0 AND reducao_max_24h <= 1"
    " AND queda_ctr_fadiga > 0 AND queda_ctr_fadiga <= 1"
    " AND tolerancia_acima_alvo >= 0 AND tolerancia_acima_alvo <= 1"
)
POSITIVOS = (
    "teto_orcamento_diario > 0 AND teto_orcamento_mensal >= teto_orcamento_diario"
    " AND gasto_minimo_para_julgar > 0 AND {campo}"
    " AND intervalo_min_entre_ajustes_h >= 0"
)


def _trocar_checks(fracoes: str, positivos: str) -> None:
    op.drop_constraint(op.f("ck_regras_conta_fracoes_validas"), "regras_conta", type_="check")
    op.drop_constraint(op.f("ck_regras_conta_valores_positivos"), "regras_conta", type_="check")
    op.create_check_constraint("fracoes_validas", "regras_conta", fracoes)
    op.create_check_constraint("valores_positivos", "regras_conta", positivos)


def upgrade() -> None:
    op.add_column(
        "regras_conta",
        sa.Column(
            "multiplo_cpa_fadiga",
            sa.Numeric(precision=6, scale=2),
            server_default="2.0",
            nullable=False,
        ),
    )
    op.drop_constraint(op.f("ck_regras_conta_fracoes_validas"), "regras_conta", type_="check")
    op.drop_constraint(op.f("ck_regras_conta_valores_positivos"), "regras_conta", type_="check")
    op.drop_column("regras_conta", "frequencia_limite")
    op.drop_column("regras_conta", "queda_ctr_fadiga")
    op.create_check_constraint("fracoes_validas", "regras_conta", FRACOES_SEM_CTR)
    op.create_check_constraint(
        "valores_positivos", "regras_conta", POSITIVOS.format(campo="multiplo_cpa_fadiga > 1")
    )


def downgrade() -> None:
    op.add_column(
        "regras_conta",
        sa.Column(
            "frequencia_limite",
            sa.Numeric(precision=6, scale=2),
            server_default="3.0",
            nullable=False,
        ),
    )
    op.add_column(
        "regras_conta",
        sa.Column(
            "queda_ctr_fadiga",
            sa.Numeric(precision=6, scale=4),
            server_default="0.20",
            nullable=False,
        ),
    )
    _trocar_checks(FRACOES_COM_CTR, POSITIVOS.format(campo="frequencia_limite > 0"))
    op.drop_column("regras_conta", "multiplo_cpa_fadiga")
