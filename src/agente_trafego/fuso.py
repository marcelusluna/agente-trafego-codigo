"""Fuso da conta de anúncio. A Meta às vezes devolve nomes antigos ("Brazil/East");
um nome que o sistema não reconheça cai no horário de Brasília em vez de derrubar a
análise da conta."""

import logging
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

log = logging.getLogger(__name__)
PADRAO = "America/Sao_Paulo"


@lru_cache
def fuso(nome: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(nome or PADRAO)
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("fuso desconhecido %r; usando %s", nome, PADRAO)
        return ZoneInfo(PADRAO)


def fuso_da_conta(conta) -> ZoneInfo:
    return fuso(getattr(conta, "fuso", None))
