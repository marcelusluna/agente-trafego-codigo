"""Cadastra uma organização e o primeiro usuário dela, com papel admin.

Uso: uv run python scripts/criar_organizacao.py --nome "Agência X" \
        --admin-nome "Fulano" --admin-telefone "+55 11 99999-8888" [--admin-email x@y.com]
"""

import argparse
import asyncio
import sys

from agente_trafego import telefone
from agente_trafego.db.models import Organizacao, Papel, Usuario
from agente_trafego.db.repositorios import usuario_por_telefone
from agente_trafego.db.session import get_sessionmaker


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--nome", required=True, help="nome da organização")
    p.add_argument("--admin-nome", required=True)
    p.add_argument("--admin-telefone", required=True)
    p.add_argument("--admin-email")
    a = p.parse_args()
    numero = telefone.normalizar(a.admin_telefone)
    async with get_sessionmaker()() as s:
        if existente := await usuario_por_telefone(s, numero):
            u, org = existente
            print(f"Telefone já cadastrado: {u.nome} na organização {org.nome} (id={org.id})")
            return 1
        org = Organizacao(nome=a.nome)
        s.add(org)
        await s.flush()
        admin = Usuario(
            organizacao_id=org.id,
            nome=a.admin_nome,
            papel=Papel.ADMIN,
            telefone_whatsapp=numero,
            email=a.admin_email,
        )
        s.add(admin)
        await s.commit()
    print(f"Organização criada: {org.nome} id={org.id}")
    print(f"Admin: {admin.nome} ({admin.telefone_whatsapp}) id={admin.id}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
