"""Cadastra um usuário em uma organização existente.

Uso: uv run python scripts/criar_usuario.py --organizacao-id <uuid> --nome "Fulano" \
        --papel gestor [--telefone "+55 11 99999-8888"] [--email x@y.com] [--slack-user-id U123]
        [--gestor-responsavel 5511999998888]
Papéis: admin, coordenador, gestor, assistente (ARQUITETURA.md, seção 4.3).
O assistente precisa de --gestor-responsavel (telefone ou id): enxerga a carteira desse gestor.
"""

import argparse
import asyncio
import sys
import uuid

from _comum import resolver_usuario

from agente_trafego import telefone
from agente_trafego.db.models import Organizacao, Papel, Usuario
from agente_trafego.db.repositorios import usuario_por_telefone
from agente_trafego.db.session import get_sessionmaker


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--organizacao-id", required=True, type=uuid.UUID)
    p.add_argument("--nome", required=True)
    p.add_argument("--papel", required=True, choices=[x.value for x in Papel])
    p.add_argument("--telefone")
    p.add_argument("--email")
    p.add_argument("--slack-user-id")
    p.add_argument("--gestor-responsavel", help="só para assistente: telefone ou id do gestor")
    a = p.parse_args()
    papel = Papel(a.papel)
    if (papel == Papel.ASSISTENTE) != bool(a.gestor_responsavel):
        print("--gestor-responsavel é obrigatório para assistente e só vale para ele.")
        return 1
    numero = telefone.normalizar(a.telefone) if a.telefone else None
    async with get_sessionmaker()() as s:
        org = await s.get(Organizacao, a.organizacao_id)
        if org is None:
            print("Organização não encontrada.")
            return 1
        if numero and (existente := await usuario_por_telefone(s, numero)):
            print(f"Telefone já cadastrado para {existente[0].nome} ({existente[1].nome}).")
            return 1
        gestor_id = None
        if a.gestor_responsavel:
            gestor = await resolver_usuario(s, org.id, a.gestor_responsavel)
            if gestor is None or gestor.papel != Papel.GESTOR:
                print("Gestor responsável não encontrado (precisa ser um gestor da organização).")
                return 1
            gestor_id = gestor.id
        u = Usuario(
            organizacao_id=org.id,
            nome=a.nome,
            papel=papel,
            telefone_whatsapp=numero,
            email=a.email,
            slack_user_id=a.slack_user_id,
            gestor_responsavel_id=gestor_id,
        )
        s.add(u)
        await s.commit()
    print(f"Usuário criado: {u.nome} ({u.papel.value}) em {org.nome} id={u.id}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
