"""Coleta manual de uma conta da Meta: estrutura, métricas, textos, pixels e alterações.

Uso: uv run python scripts/coletar_conta.py --telefone 5511999998888 --conta act_123
     uv run python scripts/coletar_conta.py --telefone 5511999998888 --todas
         [--dias 90]

`--conta` aceita o id da conta (com ou sem act_) ou parte do nome. A primeira coleta
traz 90 dias (seção 11.1, item 8). Rodar de novo é seguro: atualiza sem duplicar.
Só lê a Meta; nada é alterado nas contas. O token é lido cifrado do banco e nunca
aparece na tela.
"""

import argparse
import asyncio
import sys

from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.repositorios import usuario_por_telefone
from agente_trafego.db.session import get_sessionmaker
from agente_trafego.integracoes.coleta import coletar_conta
from agente_trafego.integracoes.meta.cliente import ErroMeta, get_fabrica_meta
from agente_trafego.integracoes.meta.conexao import SemConexaoMeta, token_da_conta
from agente_trafego.seguranca.cripto import get_cifrador


def reais(valor: float) -> str:
    return f"{valor:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def escolher(contas, ref: str):
    ref = ref.strip().removeprefix("act_")
    exatas = [c for c in contas if c.conta_externa_id == ref]
    if exatas:
        return exatas
    return [c for c in contas if ref.lower() in c.nome.lower()]


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--telefone", required=True)
    grupo = p.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--conta", help="id da conta (act_...) ou parte do nome")
    grupo.add_argument(
        "--todas",
        action="store_true",
        help="todas as contas vinculadas a um cliente que o usuário enxerga",
    )
    p.add_argument("--dias", type=int, default=90)
    a = p.parse_args()

    async with get_sessionmaker()() as s:
        encontrado = await usuario_por_telefone(s, a.telefone)
        if encontrado is None:
            print("Usuário não encontrado.")
            return 1
        usuario, _org = encontrado
        visiveis = await contas_visiveis(s, usuario)
        if a.todas:
            alvo = [c for c in visiveis if c.cliente_id is not None]
            if not alvo:
                print("Nenhuma conta vinculada a cliente.")
                return 1
            falhas = 0
            for conta in alvo:
                print(f"\nColetando {conta.nome} (act_{conta.conta_externa_id}), {a.dias} dias...")
                try:
                    token = await token_da_conta(s, conta, get_cifrador())
                    r = await coletar_conta(s, conta, get_fabrica_meta()(token), dias=a.dias)
                except SemConexaoMeta as e:
                    falhas += 1
                    print(f"  sem acesso: {e}")
                    continue
                except ErroMeta as e:
                    await s.rollback()
                    falhas += 1
                    print(f"  A Meta recusou (código {e.codigo}): {e}")
                    continue
                await s.commit()
                print(
                    f"  ok: {r.metricas} linha(s) de métricas até {r.fim:%d/%m}, gasto R$ "
                    f"{reais(r.gasto)}, {r.alteracoes_novas} alteração(ões) nova(s)"
                )
                for aviso in r.avisos:
                    print(f"  aviso: {aviso}")
            print(f"\n{len(alvo) - falhas} de {len(alvo)} contas coletadas.")
            return 1 if falhas else 0
        achadas = escolher(visiveis, a.conta)
        if len(achadas) != 1:
            print("Conta não encontrada." if not achadas else "Mais de uma conta com esse nome:")
            for c in achadas:
                print(f"  {c.nome} (act_{c.conta_externa_id})")
            return 1
        conta = achadas[0]
        try:
            token = await token_da_conta(s, conta, get_cifrador())
        except SemConexaoMeta as e:
            print(e)
            return 1

        print(f"Coletando {conta.nome} (act_{conta.conta_externa_id}), {a.dias} dias...")
        try:
            r = await coletar_conta(s, conta, get_fabrica_meta()(token), dias=a.dias)
        except ErroMeta as e:
            await s.rollback()
            print(f"A Meta recusou (código {e.codigo}): {e}")
            return 1
        await s.commit()

    print(f"Período: {r.inicio:%d/%m/%Y} a {r.fim:%d/%m/%Y}")
    print(
        "Estrutura: "
        + ", ".join(f"{n} {t}(s)" for t, n in sorted(r.objetos.items()))
        + f", {r.criativos} criativo(s)"
    )
    print(f"Métricas: {r.metricas} linha(s) por anúncio e dia, gasto R$ {reais(r.gasto)}")
    print(f"Sinais de rastreamento: {r.sinais} linha(s)")
    print(f"Alterações novas no histórico: {r.alteracoes_novas}")
    for aviso in r.avisos:
        print(f"Aviso: {aviso}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
