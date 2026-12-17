"""Conecta a BM da organização: valida o token, lista as contas e grava o token cifrado.

Uso: uv run python scripts/conectar_meta.py --telefone 5511999998888 [--business-id 123]
O telefone identifica o usuário; só um admin da organização pode conectar (seção 4.3).
O token é pedido sem eco (não aparece na tela nem fica no histórico do shell).
Também aceita o token pela entrada padrão: ... < arquivo_com_token
"""

import argparse
import asyncio
import getpass
import sys

from agente_trafego.db.models import Papel
from agente_trafego.db.repositorios import usuario_por_telefone
from agente_trafego.db.session import get_sessionmaker
from agente_trafego.integracoes.meta.cliente import ESCOPOS_NECESSARIOS, ErroMeta, get_fabrica_meta
from agente_trafego.integracoes.meta.conexao import conectar_meta
from agente_trafego.seguranca.cripto import get_cifrador


def ler_token() -> str:
    if sys.stdin.isatty():
        return getpass.getpass("Token da Meta (Usuário do Sistema): ")
    return sys.stdin.readline()


def imprimir_contas(contas) -> None:
    print(f"\n{len(contas)} conta(s) de anúncio acessível(is):")
    for c in contas:
        bm = f" | BM: {c.business_nome} ({c.business_id})" if c.business_id else ""
        print(f"  - {c.nome} | {c.id} | {c.status} | {c.moeda} | {c.fuso}{bm}")


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--telefone", required=True)
    p.add_argument("--business-id")
    a = p.parse_args()
    token = ler_token().strip()
    if not token:
        print("Token vazio.")
        return 1
    async with get_sessionmaker()() as s:
        encontrado = await usuario_por_telefone(s, a.telefone)
        if encontrado is None:
            print("Usuário não encontrado. Cadastre com scripts/criar_organizacao.py")
            return 1
        usuario, org = encontrado
        if usuario.papel != Papel.ADMIN:
            print(f"Só um admin conecta plataformas. {usuario.nome} é {usuario.papel.value}.")
            return 1
        try:
            r = await conectar_meta(
                s,
                usuario=usuario,
                token=token,
                cifrador=get_cifrador(),
                fabrica_meta=get_fabrica_meta(),
                business_id=a.business_id,
            )
        except ErroMeta as e:
            print(f"A Meta recusou o token (código {e.codigo}): {e}")
            return 1
        await s.commit()
    print(f"Meta conectada para a organização {org.nome}.")
    if r.info.expira_em:
        print(f"Validade do token: {r.info.expira_em:%d/%m/%Y %H:%M} UTC")
    else:
        print("Validade do token: não expira (ou não verificada sem META_APP_ID/SECRET)")
    if r.info.escopos is None:
        print("Permissões não verificadas (configure META_APP_ID e META_APP_SECRET).")
    elif faltando := r.info.escopos_faltando:
        print(
            f"Atenção: faltam as permissões {', '.join(sorted(faltando))} "
            f"(necessárias: {', '.join(sorted(ESCOPOS_NECESSARIOS))})."
        )
    imprimir_contas(r.contas)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
