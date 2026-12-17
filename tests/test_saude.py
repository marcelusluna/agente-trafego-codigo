from datetime import UTC, datetime
from decimal import Decimal

from agente_trafego.saude import (
    converter_saude,
    dica_reprovacao,
    motivos_reprovacao,
    valor_do_texto,
)


def test_valor_do_texto_entende_os_formatos_da_meta():
    assert valor_do_texto("Saldo disponível (R$209,99 BRL)") == Decimal("209.99")
    assert valor_do_texto("Saldo disponível (R$1.209,99 BRL)") == Decimal("1209.99")
    assert valor_do_texto("Available balance ($1,209.50 USD)") == Decimal("1209.50")
    assert valor_do_texto("Saldo disponível (R$0,00 BRL)") == Decimal("0.00")
    assert valor_do_texto("Mastercard *9999") == Decimal(9999)  # só usado em pré-paga
    assert valor_do_texto(None) is None and valor_do_texto("sem número") is None


def test_converter_saude_pre_paga():
    d = {"currency": "BRL", "is_prepay_account": True, "spend_cap": "18448",
         "amount_spent": "0", "disable_reason": 0,
         "funding_source_details": {"display_string": "Saldo disponível (R$209,99 BRL)",
                                    "type": 20}}  # fmt: skip
    s = converter_saude(d, datetime(2026, 12, 13, tzinfo=UTC))
    assert s["pre_paga"] is True and s["saldo"] == "209.99"
    assert s["limite"] == "184.48" and s["gasto_no_limite"] == "0"
    assert s["motivo_desativacao"] is None


def test_converter_saude_cartao_nao_inventa_saldo():
    d = {"currency": "BRL", "is_prepay_account": False, "spend_cap": "0",
         "amount_spent": "46201", "disable_reason": 3,
         "funding_source_details": {"display_string": "Mastercard *9999", "type": 1}}  # fmt: skip
    s = converter_saude(d)
    assert s["saldo"] is None and s["limite"] is None
    assert s["gasto_no_limite"] == "462.01" and s["motivo_desativacao"] == 3


def test_motivos_e_dicas_de_reprovacao():
    d = {"ad_review_feedback": {"global": {"Saúde e bem-estar": "  Parece que seu\nanúncio "}}}
    assert motivos_reprovacao(d) == [{"categoria": "Saúde e bem-estar",
                                      "texto": "Parece que seu anúncio"}]  # fmt: skip
    assert motivos_reprovacao({}) == []
    assert "promessa de resultado" in dica_reprovacao("Saúde e bem-estar")
    assert "afirma algo sobre quem lê" in dica_reprovacao("Atributos pessoais")
    assert dica_reprovacao("Categoria nova da Meta") is None and dica_reprovacao(None) is None
