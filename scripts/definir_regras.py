"""Grava uma versão nova das regras numéricas de uma conta (ARQUITETURA.md, seção 8.2).

Uso: uv run python scripts/definir_regras.py --telefone <coordenador ou admin> --conta act_123 \
        --metrica cpa --alvo-cpa 40 --teto-diario 500 --teto-mensal 12000 \
        [--alvo-roas 3] [--gasto-minimo 100] [--aumento-max 0.20] [--reducao-max 0.30] \
        [--frequencia-limite 3] [--queda-ctr-fadiga 0.20] [--intervalo-h 48] \
        [--evento-conversao lead] [--tolerancia 0.10] [--motivo "..."]
Sem --gasto-minimo, vale 2,5 x alvo_cpa. As versões anteriores ficam guardadas.
"""

import argparse
import asyncio
import sys
from decimal import Decimal

from pydantic import ValidationError

from agente_trafego.db.contas import SemPermissao, conta_por_externo, salvar_regras
from agente_trafego.db.models import Plataforma
from agente_trafego.db.repositorios import usuario_por_telefone
from agente_trafego.db.session import get_sessionmaker
from agente_trafego.decisao.regras import LimitesConta

OPCIONAIS = {
    "alvo_cpa": "alvo_cpa",
    "alvo_roas": "alvo_roas",
    "gasto_minimo": "gasto_minimo_para_julgar",
    "aumento_max": "aumento_max_24h",
    "reducao_max": "reducao_max_24h",
    "multiplo_fadiga": "multiplo_cpa_fadiga",
    "tolerancia": "tolerancia_acima_alvo",
}


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--telefone", required=True)
    p.add_argument("--conta", required=True, help="id da conta na Meta (act_123 ou 123)")
    p.add_argument("--metrica", required=True, choices=["cpa", "roas"])
    p.add_argument("--teto-diario", required=True, type=Decimal)
    p.add_argument("--teto-mensal", required=True, type=Decimal)
    for opcao in OPCIONAIS:
        p.add_argument(f"--{opcao.replace('_', '-')}", type=Decimal)
    p.add_argument("--intervalo-h", type=int)
    p.add_argument("--evento-conversao", help="ex.: lead, omni_purchase (padrão: o mais comum)")
    p.add_argument("--motivo", help="por que esta versão das regras existe")
    a = p.parse_args()
    dados = {
        "metrica_principal": a.metrica,
        "teto_orcamento_diario": a.teto_diario,
        "teto_orcamento_mensal": a.teto_mensal,
    }
    dados |= {campo: getattr(a, o) for o, campo in OPCIONAIS.items() if getattr(a, o) is not None}
    if a.evento_conversao:
        dados["evento_conversao"] = a.evento_conversao
    if a.intervalo_h is not None:
        dados["intervalo_min_entre_ajustes_h"] = a.intervalo_h
    try:
        limites = LimitesConta(**dados)
    except ValidationError as e:
        print(f"Regras inválidas:\n{e}")
        return 1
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
            print("Conta não encontrada nesta organização. Importe antes as contas da Meta.")
            return 1
        try:
            regra = await salvar_regras(
                s, usuario=usuario, conta=conta, limites=limites, motivo=a.motivo
            )
        except SemPermissao:
            print(f"Só coordenador ou admin altera regras. {usuario.nome} é {usuario.papel.value}.")
            return 1
        await s.commit()
    print(f"Regras v{regra.versao} gravadas para {conta.nome}.")
    print(f"Gasto mínimo para julgar: {limites.gasto_minimo_para_julgar}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
