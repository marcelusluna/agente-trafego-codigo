"""O arquivo de evals é válido sem chamar o LLM: campos existem, tipos e contas batem."""

import importlib.util
from pathlib import Path

import yaml

from agente_trafego.grafos.comando.pedido import Pedido, TipoPedido

RAIZ = Path(__file__).resolve().parents[2]
DADOS = yaml.safe_load((RAIZ / "tests" / "evals" / "pedidos.yaml").read_text())


def _avaliador():
    spec = importlib.util.spec_from_file_location(
        "avaliar", RAIZ / "scripts" / "avaliar_interpretacao.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_pelo_menos_50_casos_cobrindo_todos_os_tipos():
    casos = DADOS["casos"]
    assert len(casos) >= 50
    assert {c["esperado"]["tipo"] for c in casos} == {t.value for t in TipoPedido}


def test_campos_e_contas_validos():
    carteira = set(DADOS["carteira"])
    for c in DADOS["casos"]:
        assert set(c["esperado"]) <= set(Pedido.model_fields), c["mensagem"]
        conta = c["esperado"].get("conta")
        assert conta is None or conta in carteira, c["mensagem"]


def test_conferir():
    conferir = _avaliador().conferir
    carteira = DADOS["carteira"]
    p = Pedido(tipo="consultar", conta="c3", objeto="Campanha Black Friday", periodo_dias=7)
    assert conferir(p, {"tipo": "consultar", "conta": carteira[2], "objeto": "black friday",
                        "periodo_dias": 7}, carteira) == []  # fmt: skip
    assert conferir(p, {"conta": carteira[0]}, carteira)
    assert conferir(Pedido(tipo="consultar", conta="c99"), {"conta": None}, carteira)
