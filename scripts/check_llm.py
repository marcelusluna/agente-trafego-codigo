"""Verifica a conexão com o Claude no provedor configurado (LLM_PROVIDER).

Uso: uv run python scripts/check_llm.py
"""

import asyncio
import sys

import anthropic
from botocore.exceptions import BotoCoreError

from agente_trafego.config import get_settings
from agente_trafego.llm.fabrica import criar_llm


async def main() -> int:
    s = get_settings()
    llm = criar_llm(s)
    print(f"Provedor: {s.llm_provider} | Modelo: {llm.modelo} | Effort: {llm.effort}")
    try:
        r = await llm.ping()
    except anthropic.AuthenticationError as e:
        print(f"Falha de autenticação (confira a chave ou as credenciais AWS): {e}")
        return 1
    except anthropic.PermissionDeniedError as e:
        print(f"Sem permissão para o modelo: {e}")
        return 1
    except anthropic.NotFoundError as e:
        print(f"Modelo não encontrado: {e}")
        return 1
    except anthropic.APIConnectionError as e:
        print(f"Erro de conexão: {e}")
        return 1
    except BotoCoreError as e:
        print(f"Credenciais AWS indisponíveis ou expiradas (rode `aws login`): {e}")
        return 1
    except anthropic.CredentialsError as e:
        print(f"Sem credencial da Anthropic (defina ANTHROPIC_API_KEY no .env): {e}")
        return 1
    print(f"OK -> resposta: {r.texto!r} ({r.modelo}, {r.tokens_entrada}+{r.tokens_saida} tokens)")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
