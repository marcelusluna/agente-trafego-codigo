"""Normalização de telefones no formato usado pelo WhatsApp (E.164 sem '+')."""

import re


def normalizar(telefone: str) -> str:
    """Remove tudo que não for dígito. '+55 (11) 99999-8888' -> '5511999998888'."""
    return re.sub(r"\D", "", telefone)


def variantes(telefone: str) -> list[str]:
    """Formas equivalentes de um mesmo número, para busca do usuário.

    No Brasil, o WhatsApp às vezes entrega o `wa_id` de celulares sem o nono dígito
    (ex.: 551199998888 em vez de 5511999998888). Para números brasileiros, devolve
    as duas formas; para os demais, só o número normalizado.
    """
    n = normalizar(telefone)
    if not n.startswith("55"):
        return [n]
    ddd, local = n[2:4], n[4:]
    if len(local) == 9 and local[0] == "9":
        return [n, f"55{ddd}{local[1:]}"]
    if len(local) == 8 and local[0] in "6789":  # celular sem o nono dígito
        return [n, f"55{ddd}9{local}"]
    return [n]
