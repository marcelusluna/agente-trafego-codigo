"""Saúde da conta e motivo de reprovação (funções puras).

Saúde da conta: o que faz os anúncios pararem sem ninguém mexer em campanha. Saldo
pré-pago (Pix ou boleto) acabando, limite de gasto da conta perto do fim e conta
desativada. A Meta não tem um campo de saldo pré-pago: ele vem na descrição da forma de
pagamento ("Saldo disponível (R$209,99 BRL)"). Se o texto não tiver um valor legível, o
saldo fica vazio e nada é suposto.

Reprovação: a Meta informa a categoria da política ("Saúde e bem-estar") e um texto
genérico. A dica traduz a categoria no que costuma causar a reprovação, para o gestor
saber onde mexer. Nunca sugere esconder o conteúdo da revisão.
"""

import re
import unicodedata
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

# Moedas sem centavos: a Meta manda os valores já em unidades inteiras.
SEM_CENTAVOS = {"JPY", "KRW", "CLP", "PYG", "VND", "ISK", "HUF", "TWD", "IDR", "COP"}
PRE_PAGO = 20  # tipo de forma de pagamento "saldo armazenado"

# Motivo de desativação da conta (campo disable_reason da Meta).
MOTIVO_DESATIVACAO = {
    1: "violação das políticas de anúncios",
    2: "revisão de propriedade intelectual",
    3: "risco no pagamento",
    4: "conta inativa encerrada pela Meta",
    5: "revisão de anúncios",
    6: "revisão de integridade da empresa",
    7: "encerramento definitivo",
    8: "conta de revenda sem uso",
    9: "conta sem uso",
    11: "violação de política no Gerenciador de Negócios",
    12: "conta com informações enganosas",
    15: "conta comprometida (acesso indevido)",
}

_NUMERO = re.compile(r"\d[\d.,]*")


def _centavos(valor: Any, moeda: str) -> Decimal | None:
    try:
        d = Decimal(str(valor))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return d if moeda.upper() in SEM_CENTAVOS else d / 100


def valor_do_texto(texto: str | None) -> Decimal | None:
    """Número de um texto da Meta: "Saldo disponível (R$1.209,99 BRL)" vira 1209.99.

    O separador decimal é o último ponto ou vírgula seguido de exatamente 2 dígitos.
    """
    if not texto:
        return None
    achados = _NUMERO.findall(texto)
    if not achados:
        return None
    bruto = achados[-1].rstrip(".,")
    m = re.search(r"[.,](\d{2})$", bruto)
    inteiro = re.sub(r"[.,]", "", bruto[: m.start()] if m else bruto)
    try:
        return Decimal(f"{inteiro}.{m.group(1)}" if m else inteiro)
    except InvalidOperation:
        return None


def converter_saude(d: dict[str, Any], agora: datetime | None = None) -> dict[str, Any]:
    """Resposta da Meta para a conta (act_...) vira o dicionário `contas_anuncio.saude`."""
    moeda = str(d.get("currency") or "BRL")
    fonte = d.get("funding_source_details") or {}
    pre_paga = bool(d.get("is_prepay_account"))
    saldo = None
    if pre_paga and fonte.get("type") == PRE_PAGO:
        saldo = valor_do_texto(fonte.get("display_string"))
    limite = _centavos(d.get("spend_cap"), moeda)
    motivo = d.get("disable_reason")
    return {
        "pre_paga": pre_paga,
        "saldo": str(saldo) if saldo is not None else None,
        "limite": str(limite) if limite else None,  # 0 quer dizer sem limite
        "gasto_no_limite": str(_centavos(d.get("amount_spent"), moeda) or 0),
        "motivo_desativacao": int(motivo) if motivo else None,
        "lida_em": (agora or datetime.now(UTC)).isoformat(),
    }


def decimal(saude: dict[str, Any] | None, chave: str) -> Decimal | None:
    if not saude or saude.get(chave) in (None, ""):
        return None
    try:
        return Decimal(str(saude[chave]))
    except InvalidOperation:
        return None


def texto_motivo_desativacao(saude: dict[str, Any] | None) -> str | None:
    codigo = (saude or {}).get("motivo_desativacao")
    return MOTIVO_DESATIVACAO.get(codigo) if codigo else None


# --- reprovação ---


def motivos_reprovacao(d: dict[str, Any]) -> list[dict[str, str]]:
    """`ad_review_feedback` da Meta vira [{"categoria": ..., "texto": ...}] (só o global)."""
    feedback = (d.get("ad_review_feedback") or {}).get("global") or {}
    return [
        {"categoria": str(k).strip(), "texto": " ".join(str(v).split())}
        for k, v in feedback.items()
        if k
    ]


def _sem_acento(texto: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn"
    )


# Categoria da política (pedaço do nome, sem acento) e o que costuma causar a reprovação.
DICAS = (
    (
        "saude",
        (
            'costuma ser promessa de resultado ("emagreça 10 kg", "elimina a dor"), '
            "antes e depois ou foco em partes do corpo"
        ),
    ),
    (
        "atributos pessoais",
        (
            'costuma ser texto que afirma algo sobre quem lê ("você está '
            'endividado?", "cansada das suas manchas?")'
        ),
    ),
    (
        "financ",
        (
            "costuma ser promessa de ganho ou rendimento, ou falta das informações "
            "obrigatórias do serviço financeiro"
        ),
    ),
    ("destino", "costuma ser link fora do ar, com erro ou que não corresponde ao anúncio"),
    ("sensacional", "costuma ser imagem chocante ou texto exagerado para chamar atenção"),
    ("enganos", "costuma ser promessa que o produto não cumpre ou preço diferente do site"),
    ("alcool", "costuma ser público ou região onde a bebida não pode ser anunciada"),
    ("propriedade intelectual", "costuma ser uso de marca, logo ou imagem de terceiros"),
    ("gramatica", "costuma ser excesso de pontuação, símbolos ou maiúsculas no texto"),
    ("discrimina", "costuma ser texto que segmenta ou exclui por característica pessoal"),
)


def dica_reprovacao(categoria: str | None) -> str | None:
    if not categoria:
        return None
    nome = _sem_acento(categoria)
    return next((d for chave, d in DICAS if chave in nome), None)
