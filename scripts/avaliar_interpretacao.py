"""Mede o acerto da interpretação de pedidos (evals, ARQUITETURA.md, seção 12.3).

Roda cada caso de `tests/evals/pedidos.yaml` no nó `interpretar` com o LLM configurado no
.env e compara o formulário com o esperado. Chama o modelo rápido uma vez por caso: tem
custo (o script mostra os tokens usados ao final).

Uso:
  uv run python scripts/avaliar_interpretacao.py [--limite 10] [--mostrar-erros]
"""

import argparse
import asyncio
import sys
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import yaml

from agente_trafego.config import get_settings
from agente_trafego.grafos.comando.nos.interpretar import interpretar
from agente_trafego.llm.fabrica import criar_llm

ARQUIVO = Path(__file__).resolve().parents[1] / "tests" / "evals" / "pedidos.yaml"
AGORA = datetime(2026, 12, 10, 12, tzinfo=UTC)
META = 0.95


def _norm(v) -> str:
    s = unicodedata.normalize("NFKD", str(v)).encode("ascii", "ignore").decode()
    return " ".join(s.lower().split())


def conferir(pedido, esperado: dict, carteira: list[str]) -> list[str]:
    """Campos que não bateram (vazio = acertou)."""
    erros = []
    for campo, alvo in esperado.items():
        valor = getattr(pedido, campo, None)
        if campo == "conta":
            nome = None
            if valor and valor.lower().startswith("c") and valor[1:].isdigit():
                i = int(valor[1:]) - 1
                nome = carteira[i] if 0 <= i < len(carteira) else f"inválida:{valor}"
            ok = nome == alvo
        elif campo in ("objeto", "conta_citada"):
            ok = valor is not None and _norm(alvo) in _norm(valor)
        elif campo == "tipo":
            ok = getattr(valor, "value", valor) == alvo
        elif campo == "valor":
            ok = valor is not None and abs(float(valor) - float(alvo)) < 0.01
        else:
            ok = valor == alvo
        if not ok:
            erros.append(f"{campo}: esperado {alvo!r}, veio {getattr(valor, 'value', valor)!r}")
    return erros


async def main(limite: int | None, mostrar: bool) -> int:
    dados = yaml.safe_load(ARQUIVO.read_text())
    carteira, casos = dados["carteira"], dados["casos"][:limite]
    settings = get_settings()
    llm = criar_llm(settings)
    contas = [SimpleNamespace(nome=n) for n in carteira]
    acertos, falhas = 0, []
    for i, caso in enumerate(casos, 1):
        estado = {"texto": caso["mensagem"], "historico": caso.get("historico", []),
                  "contas": contas, "agora": AGORA, "llm": llm}  # fmt: skip
        r = await interpretar(estado)
        pedido = r.get("pedido")
        erros = (
            ["sem pedido (formato inválido ou erro)"]
            if pedido is None
            else conferir(pedido, caso["esperado"], carteira)
        )
        if erros:
            falhas.append((caso["mensagem"], erros))
        else:
            acertos += 1
        print(f"\r{i}/{len(casos)}", end="", file=sys.stderr)
    print(file=sys.stderr)
    taxa = acertos / len(casos)
    print(f"Acerto: {acertos}/{len(casos)} = {taxa:.1%} (meta: acima de {META:.0%})")
    for modelo, uso in getattr(llm, "uso", {}).items():
        print(f"Tokens ({modelo}): {uso['entrada']:,} de entrada, {uso['saida']:,} de saída")
    if mostrar or taxa <= META:
        for msg, erros in falhas:
            print(f"\n✗ {msg}\n  " + "\n  ".join(erros))
    return 0 if taxa > META else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--limite", type=int)
    p.add_argument("--mostrar-erros", action="store_true")
    a = p.parse_args()
    sys.exit(asyncio.run(main(a.limite, a.mostrar_erros)))
