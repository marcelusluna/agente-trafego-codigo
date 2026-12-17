"""Define o gestor e o coordenador de um cliente (a carteira).

Uso: uv run python scripts/atribuir_carteira.py --organizacao-id <uuid> --cliente "Clínica X" \
        --gestor 5511999998888 --coordenador 5511988887777
Gestor e coordenador podem ser informados pelo telefone ou pelo id. O coordenador é
obrigatório; em agências pequenas, use o admin.
"""

import argparse
import asyncio
import sys
import uuid

from _comum import resolver_usuario

from agente_trafego.db.contas import ErroCadastro, atribuir_carteira, cliente_por_nome
from agente_trafego.db.session import get_sessionmaker


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--organizacao-id", required=True, type=uuid.UUID)
    p.add_argument("--cliente", required=True, help="nome ou apelido do cliente")
    p.add_argument("--gestor", required=True, help="telefone ou id")
    p.add_argument("--coordenador", required=True, help="telefone ou id")
    a = p.parse_args()
    oid = a.organizacao_id
    async with get_sessionmaker()() as s:
        cliente = await cliente_por_nome(s, organizacao_id=oid, nome=a.cliente)
        gestor = await resolver_usuario(s, oid, a.gestor)
        coord = await resolver_usuario(s, oid, a.coordenador)
        for rotulo, achado in (("Cliente", cliente), ("Gestor", gestor), ("Coordenador", coord)):
            if achado is None:
                print(f"{rotulo} não encontrado nesta organização.")
                return 1
        try:
            await atribuir_carteira(
                s,
                organizacao_id=oid,
                cliente_id=cliente.id,
                gestor_id=gestor.id,
                coordenador_id=coord.id,
            )
        except ErroCadastro as e:
            print(f"Não foi possível: {e}.")
            return 1
        await s.commit()
    print(f"Carteira de {cliente.nome}: gestor {gestor.nome}, coordenador {coord.nome}.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
