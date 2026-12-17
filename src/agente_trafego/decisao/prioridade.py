"""Prioridade da fila entre as contas de um usuário (ARQUITETURA.md, seção 8.7).

prioridade = 40 x desvio_meta + 25 x propostas_pendentes_norm + 15 x gasto_relativo
           + 10 x alertas_criticos + 10 x dias_sem_revisao_norm

Cada termo fica entre 0 e 1, então a prioridade vai de 0 a 100. Os pesos podem vir da
configuração do espaço; os padrões estão em `PESOS`.
"""

from dataclasses import dataclass
from decimal import Decimal

PESOS = {
    "desvio_meta": 40.0,
    "propostas_pendentes": 25.0,
    "gasto_relativo": 15.0,
    "alertas_criticos": 10.0,
    "dias_sem_revisao": 10.0,
}
DIAS_SEM_REVISAO_MAX = 14


@dataclass(frozen=True)
class SituacaoConta:
    conta_id: str
    metrica_principal: str  # "cpa" ou "roas"
    alvo: Decimal
    valor_atual: Decimal | None  # CPA ou ROAS recente; None = sem conversão
    gasto_diario: Decimal
    propostas_pendentes: int = 0
    alerta_critico: bool = False
    dias_sem_revisao: int = 0


def _limitar(x: float) -> float:
    return max(0.0, min(1.0, x))


def desvio_meta(s: SituacaoConta) -> float:
    """Quanto a conta está pior que o alvo, entre 0 (no alvo ou melhor) e 1 (2x pior)."""
    if s.valor_atual is None:
        return 1.0 if s.gasto_diario > 0 else 0.0  # gastando sem converter
    if s.metrica_principal == "cpa":
        return _limitar(float(s.valor_atual / s.alvo) - 1)
    if s.valor_atual <= 0:
        return 1.0
    return _limitar(float(s.alvo / s.valor_atual) - 1)


def priorizar(
    contas: list[SituacaoConta], pesos: dict[str, float] | None = None
) -> list[tuple[SituacaoConta, float, dict[str, float]]]:
    """Contas da mais para a menos urgente, com a nota e o peso de cada termo."""
    p = PESOS | (pesos or {})
    max_prop = max((c.propostas_pendentes for c in contas), default=0)
    max_gasto = max((c.gasto_diario for c in contas), default=Decimal(0))
    out = []
    for c in contas:
        termos = {
            "desvio_meta": desvio_meta(c),
            "propostas_pendentes": c.propostas_pendentes / max_prop if max_prop else 0.0,
            "gasto_relativo": float(c.gasto_diario / max_gasto) if max_gasto else 0.0,
            "alertas_criticos": 1.0 if c.alerta_critico else 0.0,
            "dias_sem_revisao": min(c.dias_sem_revisao, DIAS_SEM_REVISAO_MAX)
            / DIAS_SEM_REVISAO_MAX,
        }
        nota = sum(p[k] * v for k, v in termos.items())
        out.append((c, round(nota, 4), termos))
    return sorted(out, key=lambda x: (-x[1], x[0].conta_id))
