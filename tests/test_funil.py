from datetime import UTC, datetime, timedelta

from agente_trafego.rotina.funil import Linha, mascarar, relatorio

T = datetime(2026, 12, 11, 18, tzinfo=UTC)


def test_relatorio_do_funil():
    linhas = [
        Linha("Ana", "5527****4444", T, T + timedelta(minutes=2), T + timedelta(minutes=5)),
        Linha("Bruno", "5511****2222", T, T + timedelta(minutes=1), None),
        Linha("Caio", "5521****3333", T, None, None),
    ]
    r = relatorio(linhas, 30)
    assert "Entraram: 3" in r and "Conectaram o Facebook: 2 (67%)" in r
    assert "Receberam o primeiro resumo: 1 (33%)" in r and "(mediana): 5.0 min" in r
    assert "Bruno (5511****2222): conectou, sem resumo" in r
    assert "Caio (5521****3333): entrou, sem conectar" in r


def test_mascara_telefone():
    assert mascarar("5527999998888") == "5527****8888"
    assert mascarar(None) == "****"
