"""Cadastra um cliente da organização.

Uso: uv run python scripts/criar_cliente.py --organizacao-id <uuid> --nome "Clínica X" \
        [--apelido "clinica"] [--apelido "cx"] [--nicho saude] \
        [--ficha '{"oferta": "Implante", "ticket_medio": "900", "conversao_principal": "lead"}']
Campos da ficha: os de memoria.ficha.FichaCliente (nicho, oferta, ticket_medio, margem,
publico, metas, conversao_principal, sazonalidade, linha_editorial...).
"""

import argparse
import asyncio
import sys
import uuid

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from agente_trafego.db.contas import criar_cliente
from agente_trafego.db.models import Organizacao
from agente_trafego.db.session import get_sessionmaker
from agente_trafego.memoria.ficha import FichaCliente


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--organizacao-id", required=True, type=uuid.UUID)
    p.add_argument("--nome", required=True)
    p.add_argument("--apelido", action="append", default=[])
    p.add_argument("--nicho")
    p.add_argument("--ficha", default="{}", help="JSON com os campos da ficha")
    a = p.parse_args()
    try:
        ficha = FichaCliente.model_validate_json(a.ficha)
    except ValidationError as e:
        print(f"Ficha inválida:\n{e}")
        return 1
    async with get_sessionmaker()() as s:
        if await s.get(Organizacao, a.organizacao_id) is None:
            print("Organização não encontrada.")
            return 1
        try:
            c = await criar_cliente(
                s,
                organizacao_id=a.organizacao_id,
                nome=a.nome,
                apelidos=a.apelido,
                nicho=a.nicho,
                ficha=ficha,
            )
            await s.commit()
        except IntegrityError:
            print(f"Já existe um cliente chamado {a.nome!r} nesta organização.")
            return 1
    print(f"Cliente criado: {c.nome} id={c.id}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
