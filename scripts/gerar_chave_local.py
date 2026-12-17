"""Gera uma chave AES-256 para CRIPTO_CHAVE_LOCAL (só desenvolvimento).

Uso: uv run python scripts/gerar_chave_local.py
Cole a linha impressa no .env. Trocar a chave torna ilegíveis os tokens já gravados.
"""

import base64
import os

print("CRIPTO_CHAVE_LOCAL=" + base64.b64encode(os.urandom(32)).decode())
