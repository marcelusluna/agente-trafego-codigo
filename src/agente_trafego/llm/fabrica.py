from functools import lru_cache

from agente_trafego.config import Settings, get_settings
from agente_trafego.llm.claude import ClaudeMensagens


def criar_llm(settings: Settings) -> ClaudeMensagens:
    """Escolhe o provedor do Claude pelo LLM_PROVIDER do .env."""
    if settings.llm_provider == "anthropic":
        from agente_trafego.llm.anthropic_api import ClaudeAnthropic

        return ClaudeAnthropic(settings)
    if settings.llm_provider == "bedrock_classico":
        from agente_trafego.llm.bedrock import ClaudeBedrockClassico

        return ClaudeBedrockClassico(settings)
    from agente_trafego.llm.bedrock import ClaudeBedrock

    return ClaudeBedrock(settings)


@lru_cache
def get_llm() -> ClaudeMensagens:
    """Dependency do FastAPI."""
    return criar_llm(get_settings())
