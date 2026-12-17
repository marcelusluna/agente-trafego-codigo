"""Verifica a conexão com o Claude no Bedrock.  Uso: uv run python scripts/check_bedrock.py"""

import asyncio
import sys

import anthropic
from botocore.exceptions import BotoCoreError

from agente_trafego.config import get_settings
from agente_trafego.llm.bedrock import ClaudeBedrock


async def main() -> int:
    s = get_settings()
    print(f"Região: {s.aws_region} | Modelo: {s.bedrock_model_id}")
    try:
        r = await ClaudeBedrock(s).ping()
    except anthropic.AuthenticationError as e:
        print(f"Falha de autenticação AWS: {e}")
        return 1
    except anthropic.PermissionDeniedError as e:
        print(f"Sem permissão para o modelo (habilite o acesso no console do Bedrock): {e}")
        return 1
    except anthropic.NotFoundError as e:
        print(f"Modelo não encontrado nesta região: {e}")
        return 1
    except BotoCoreError as e:
        print(f"Credenciais AWS indisponíveis ou expiradas (rode `aws login`): {e}")
        return 1
    except anthropic.APIConnectionError as e:
        print(f"Erro de conexão: {e}")
        return 1
    print(f"OK -> resposta: {r.texto!r} ({r.modelo}, {r.tokens_entrada}+{r.tokens_saida} tokens)")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
