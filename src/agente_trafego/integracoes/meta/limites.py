"""Limites de chamada da Meta (ARQUITETURA.md, seção 11.1, item 4).

A Meta informa o consumo em cabeçalhos de cada resposta. Lemos todos e desaceleramos
antes de chegar a 100%, porque um bloqueio por limite trava a conta por minutos e
atrapalha todas as organizações que dividem o app:

- `x-app-usage`: uso do app (porcentagens de chamadas, CPU e tempo).
- `x-ad-account-usage`: uso da conta de anúncio (`acc_id_util_pct`, `reset_time_duration`).
- `x-business-use-case-usage`: uso por BM e caso de uso, com
  `estimated_time_to_regain_access` em minutos quando já bloqueou.

A política é simples e conservadora: abaixo de 75% segue normal; entre 75% e 95% espera
alguns segundos, crescendo com o uso; acima de 95% espera o tempo de recuperação que a
Meta informar (ou 60 segundos).
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass

LIMITE_DESACELERAR = 75.0
LIMITE_PARAR = 95.0
ESPERA_MAXIMA_S = 300.0


@dataclass(frozen=True)
class UsoMeta:
    pct: float  # o maior uso entre todos os cabeçalhos
    recuperar_em_s: float  # tempo informado pela Meta para liberar (0 se não informado)


def _json(valor: str | None) -> object:
    if not valor:
        return None
    try:
        return json.loads(valor)
    except ValueError:
        return None


def ler_uso(cabecalhos: Mapping[str, str]) -> UsoMeta:
    h = {k.lower(): v for k, v in cabecalhos.items()}
    pcts: list[float] = []
    recuperar = 0.0

    app = _json(h.get("x-app-usage"))
    if isinstance(app, dict):
        pcts += [float(app.get(k) or 0) for k in ("call_count", "total_cputime", "total_time")]

    conta = _json(h.get("x-ad-account-usage"))
    if isinstance(conta, dict):
        pcts.append(float(conta.get("acc_id_util_pct") or 0))
        recuperar = max(recuperar, float(conta.get("reset_time_duration") or 0))

    negocio = _json(h.get("x-business-use-case-usage"))
    if isinstance(negocio, dict):
        for usos in negocio.values():
            for u in usos if isinstance(usos, list) else []:
                pcts += [
                    float(u.get(k) or 0) for k in ("call_count", "total_cputime", "total_time")
                ]
                minutos = float(u.get("estimated_time_to_regain_access") or 0)
                recuperar = max(recuperar, minutos * 60)

    return UsoMeta(pct=max(pcts, default=0.0), recuperar_em_s=recuperar)


def espera_necessaria(uso: UsoMeta) -> float:
    """Segundos a esperar antes da próxima chamada."""
    if uso.pct >= LIMITE_PARAR:
        return min(uso.recuperar_em_s or 60.0, ESPERA_MAXIMA_S)
    if uso.pct >= LIMITE_DESACELERAR:
        # 75% -> 2 s, 95% -> 20 s
        return 2.0 + (uso.pct - LIMITE_DESACELERAR) * 0.9
    return 0.0
