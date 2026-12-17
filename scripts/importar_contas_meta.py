"""Importa as contas de anúncio da conexão Meta e vincula cada uma a um cliente.

Uso: uv run python scripts/importar_contas_meta.py --telefone 5511999998888
         [--vincular act_123="Clínica X"] [--vincular 456="Loja Y"] [--sem-perguntas]

1. Lista as contas que o token da organização enxerga e grava (ou atualiza) cada uma.
   Rodar de novo é seguro: não duplica e não desfaz vínculos nem níveis de autonomia.
2. Aplica os --vincular (cria o cliente se ainda não existir).
3. Para cada conta ainda sem cliente, pergunta a qual cliente ela pertence
   (a não ser com --sem-perguntas ou sem terminal interativo).

Só um admin da organização importa contas (seção 4.3: conectar plataformas).
"""

import argparse
import asyncio
import sys

from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.contas import (
    cliente_por_nome,
    conta_por_externo,
    criar_cliente,
    gravar_contas_meta,
    listar_clientes,
    listar_contas,
    vincular_conta,
)
from agente_trafego.db.models import Cliente, ContaAnuncio, Plataforma
from agente_trafego.db.repositorios import usuario_por_telefone
from agente_trafego.db.session import get_sessionmaker
from agente_trafego.integracoes.meta.cliente import ErroMeta, get_fabrica_meta
from agente_trafego.integracoes.meta.conexao import SemConexaoMeta, meta_listar_contas
from agente_trafego.seguranca.cripto import get_cifrador
from agente_trafego.seguranca.permissoes import Acao, pode


def ler_vinculos(pares: list[str]) -> list[tuple[str, str]]:
    vinculos = []
    for par in pares:
        conta, sep, cliente = par.partition("=")
        if not sep or not conta.strip() or not cliente.strip():
            raise SystemExit(f'--vincular inválido: {par!r} (use act_123="Cliente")')
        vinculos.append((conta.strip(), cliente.strip()))
    return vinculos


async def cliente_ou_novo(s: AsyncSession, organizacao_id, nome: str) -> Cliente:
    achado = await cliente_por_nome(s, organizacao_id=organizacao_id, nome=nome)
    if achado:
        return achado
    novo = await criar_cliente(s, organizacao_id=organizacao_id, nome=nome)
    print(f"  cliente novo: {novo.nome}")
    return novo


async def perguntar(s: AsyncSession, organizacao_id, conta: ContaAnuncio) -> bool:
    """Pergunta o cliente de uma conta. Devolve False se a pessoa quiser parar."""
    clientes = await listar_clientes(s, organizacao_id=organizacao_id)
    print(f"\nConta {conta.nome} (act_{conta.conta_externa_id}) | {conta.status.value}")
    for i, c in enumerate(clientes, 1):
        print(f"  [{i}] {c.nome}")
    resp = input("Cliente: número, n = novo, Enter = pular, s = sair > ").strip().lower()
    if resp == "s":
        return False
    if not resp:
        return True
    if resp == "n":
        nome = input("Nome do cliente novo: ").strip()
        if not nome:
            return True
        cliente = await cliente_ou_novo(s, organizacao_id, nome)
    elif resp.isdigit() and 1 <= int(resp) <= len(clientes):
        cliente = clientes[int(resp) - 1]
    else:
        print("  Opção inválida, conta pulada.")
        return True
    await vincular_conta(s, organizacao_id=organizacao_id, conta_id=conta.id, cliente_id=cliente.id)
    print(f"  vinculada a {cliente.nome}")
    return True


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--telefone", required=True, help="telefone de um admin da organização")
    p.add_argument("--vincular", action="append", default=[], metavar='CONTA="CLIENTE"')
    p.add_argument("--sem-perguntas", action="store_true")
    a = p.parse_args()
    vinculos = ler_vinculos(a.vincular)

    async with get_sessionmaker()() as s:
        encontrado = await usuario_por_telefone(s, a.telefone)
        if encontrado is None:
            print("Usuário não encontrado.")
            return 1
        usuario, org = encontrado
        if not pode(usuario, Acao.GERENCIAR_ORGANIZACAO, organizacao_id=org.id):
            print(f"Só um admin importa contas. {usuario.nome} é {usuario.papel.value}.")
            return 1
        try:
            contas_meta = await meta_listar_contas(
                s, usuario=usuario, cifrador=get_cifrador(), fabrica_meta=get_fabrica_meta()
            )
        except SemConexaoMeta as e:
            await s.commit()  # grava a marcação de conexão expirada, se houver
            print(e)
            return 1
        except ErroMeta as e:
            print(f"Erro da Meta (código {e.codigo}): {e}")
            return 1
        gravadas = await gravar_contas_meta(s, organizacao_id=org.id, contas=contas_meta)
        await s.commit()
        print(f"{len(gravadas)} conta(s) da Meta gravadas para {org.nome}.")

        for externo, nome_cliente in vinculos:
            conta = await conta_por_externo(
                s, organizacao_id=org.id, plataforma=Plataforma.META, conta_externa_id=externo
            )
            if conta is None:
                print(f"  {externo}: conta não encontrada na conexão, ignorada.")
                continue
            cliente = await cliente_ou_novo(s, org.id, nome_cliente)
            await vincular_conta(s, organizacao_id=org.id, conta_id=conta.id, cliente_id=cliente.id)
            print(f"  {conta.nome} vinculada a {cliente.nome}")
        await s.commit()

        if not a.sem_perguntas and sys.stdin.isatty():
            try:
                for conta in await listar_contas(s, organizacao_id=org.id, sem_cliente=True):
                    if not await perguntar(s, org.id, conta):
                        break
                    await s.commit()
            except (KeyboardInterrupt, EOFError):
                print()
            await s.commit()

        todas = await listar_contas(s, organizacao_id=org.id)
        soltas = [c for c in todas if c.cliente_id is None]
    print(f"\nResumo: {len(todas) - len(soltas)} vinculada(s), {len(soltas)} sem cliente.")
    for c in soltas:
        print(f"  sem cliente: {c.nome} (act_{c.conta_externa_id})")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
