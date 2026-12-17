"""Lista as contas de anúncio da organização usando o token guardado (cifrado) no banco.

Uso: uv run python scripts/listar_contas_meta.py --telefone 5511999998888
O telefone identifica o usuário e, por ele, a organização.
"""

import argparse
import asyncio
import sys

from conectar_meta import imprimir_contas

from agente_trafego.db.repositorios import usuario_por_telefone
from agente_trafego.db.session import get_sessionmaker
from agente_trafego.integracoes.meta.cliente import ErroMeta, get_fabrica_meta
from agente_trafego.integracoes.meta.conexao import SemConexaoMeta, meta_listar_contas
from agente_trafego.seguranca.cripto import get_cifrador


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--telefone", required=True)
    a = p.parse_args()
    async with get_sessionmaker()() as s:
        encontrado = await usuario_por_telefone(s, a.telefone)
        if encontrado is None:
            print("Usuário não encontrado.")
            return 1
        usuario, _ = encontrado
        try:
            contas = await meta_listar_contas(
                s, usuario=usuario, cifrador=get_cifrador(), fabrica_meta=get_fabrica_meta()
            )
        except SemConexaoMeta as e:
            await s.commit()  # grava a marcação de conexão expirada, se houver
            print(e)
            return 1
        except ErroMeta as e:
            print(f"Erro da Meta (código {e.codigo}): {e}")
            return 1
    imprimir_contas(contas)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
