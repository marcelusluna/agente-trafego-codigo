"""Muda o nível de autonomia de uma conta e registra o motivo (ARQUITETURA.md, seção 4.4).

Uso: uv run python scripts/alterar_autonomia.py --telefone <coordenador ou admin> \
        --conta act_123 --nivel 2 --motivo "30 dias no nível 1 com 95% de aprovação"
Níveis: 1 copiloto, 2 assistido, 3 autônomo. Quem mudou, quando e por quê ficam em
historico_autonomia.
"""

import argparse
import asyncio
import sys

from agente_trafego.db.contas import (
    ErroCadastro,
    SemPermissao,
    alterar_nivel_autonomia,
    conta_por_externo,
)
from agente_trafego.db.models import Plataforma
from agente_trafego.db.repositorios import usuario_por_telefone
from agente_trafego.db.session import get_sessionmaker


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--telefone", required=True)
    p.add_argument("--conta", required=True, help="id da conta na Meta (act_123 ou 123)")
    p.add_argument("--nivel", required=True, type=int, choices=[1, 2, 3])
    p.add_argument("--motivo", required=True)
    a = p.parse_args()
    async with get_sessionmaker()() as s:
        encontrado = await usuario_por_telefone(s, a.telefone)
        if encontrado is None:
            print("Usuário não encontrado.")
            return 1
        usuario, org = encontrado
        conta = await conta_por_externo(
            s, organizacao_id=org.id, plataforma=Plataforma.META, conta_externa_id=a.conta
        )
        if conta is None:
            print("Conta não encontrada nesta organização.")
            return 1
        try:
            h = await alterar_nivel_autonomia(
                s, usuario=usuario, conta=conta, novo_nivel=a.nivel, motivo=a.motivo
            )
        except SemPermissao:
            print(
                f"Só coordenador ou admin muda autonomia. {usuario.nome} é {usuario.papel.value}."
            )
            return 1
        except ErroCadastro as e:
            print(f"Não foi possível: {e}.")
            return 1
        await s.commit()
    print(f"{conta.nome}: nível {h.nivel_anterior} -> {h.nivel_novo} ({h.motivo}).")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
