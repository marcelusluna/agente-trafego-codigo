"""Guardrail dos números (ARQUITETURA.md, seção 12.2, item 4).

Os números vêm prontos do motor, cada um com um marcador (`{n7}`). O LLM escreve a
resposta usando os marcadores, e o código troca cada marcador pelo valor. Depois, toda
sequência de dígitos que sobrou no texto precisa existir em algum lugar do que o LLM
recebeu (dados, nomes de campanha, itens da base, a própria mensagem do gestor). Um
número que o LLM calculou ou inventou ("subiu 18%" quando o dado era 17%) não existe na
entrada e reprova a resposta.
"""

import re
from decimal import Decimal

_MARCADOR = re.compile(r"\{(n\d+)\}")
_NUMERO = re.compile(r"\d+(?:[.,]\d+)*")


def _variantes(token: str) -> set[str]:
    """Formas equivalentes de um número escrito: '6,10', '6.1' e '6,1' se encontram.

    Os separadores somem (a Meta e o motor escrevem 1.234,50; o LLM às vezes 1234.5) e os
    zeros no fim da parte decimal também. Zeros de números inteiros ficam: '10' não é '1'.
    """
    digitos = re.sub(r"[.,]", "", token)
    variantes = {digitos}
    m = re.fullmatch(r"(.*)[.,](\d+)", token)
    if m:
        inteira, fracao = re.sub(r"[.,]", "", m.group(1)), m.group(2).rstrip("0")
        variantes.add(inteira + fracao)
    return variantes


def tokens_numericos(texto: str) -> set[str]:
    return {v for t in _NUMERO.findall(texto) for v in _variantes(t)}


def reais(v) -> str:
    if v is None:
        return "-"
    return f"R$ {float(v):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def inteiro(v) -> str:
    return f"{round(float(v)):,}".replace(",", ".")


def percentual(v, sinal: bool = False, casas: int = 0) -> str:
    """0,183 vira '18%' (ou '+18%'); com casas=2, 0,0096 vira '0,96%'."""
    texto = f"{float(v) * 100:{'+' if sinal else ''}.{casas}f}%".replace(".", ",")
    return texto.replace("-", "−") if sinal else texto


def decimal(v, casas: int = 2) -> str:
    return f"{float(v):.{casas}f}".replace(".", ",")


class Numeros:
    """Registro dos números de uma resposta. `add` devolve o marcador a usar no texto."""

    def __init__(self) -> None:
        self.valores: dict[str, str] = {}

    def add(self, valor_formatado: str) -> str:
        chave = f"n{len(self.valores) + 1}"
        self.valores[chave] = valor_formatado
        return "{" + chave + "} (= " + valor_formatado + ")"

    def reais(self, v) -> str:
        return self.add(reais(v))

    def inteiro(self, v) -> str:
        return self.add(inteiro(v))

    def pct(self, v, sinal: bool = False, casas: int = 0) -> str:
        return self.add(percentual(v, sinal, casas))

    def decimal(self, v, casas: int = 2) -> str:
        return self.add(decimal(v, casas))

    def substituir(self, texto: str) -> tuple[str, list[str]]:
        """Troca os marcadores. Devolve o texto e os marcadores que não existem."""
        desconhecidos: list[str] = []

        def troca(m: re.Match) -> str:
            if m.group(1) in self.valores:
                return self.valores[m.group(1)]
            desconhecidos.append(m.group(0))
            return m.group(0)

        return _MARCADOR.sub(troca, texto), desconhecidos


def numeros_estranhos(texto_llm: str, entrada: str) -> list[str]:
    """Números do texto do LLM (fora dos marcadores) que não aparecem na entrada."""
    sem_marcadores = _MARCADOR.sub(" ", texto_llm)
    permitidos = tokens_numericos(entrada)
    return sorted({t for t in _NUMERO.findall(sem_marcadores) if not _variantes(t) & permitidos})


def para_decimal(v) -> Decimal | None:
    return None if v is None else Decimal(str(v))
