"""Claude via API direta da Anthropic."""

from anthropic import AsyncAnthropic

from agente_trafego.config import Settings, get_settings
from agente_trafego.llm.claude import ClaudeMensagens

BETA_FALLBACK = "server-side-fallback-2026-07-01"


def criar_cliente(settings: Settings) -> AsyncAnthropic:
    chave = settings.anthropic_api_key.get_secret_value()
    # Sem chave no .env, o SDK procura sozinho (variável ANTHROPIC_API_KEY ou `ant auth login`).
    return AsyncAnthropic(api_key=chave) if chave else AsyncAnthropic()


class ClaudeAnthropic(ClaudeMensagens):
    def __init__(self, settings: Settings | None = None, cliente=None) -> None:
        self.settings = settings or get_settings()
        extra = {}
        if self.settings.anthropic_fallbacks:
            # Se o modelo recusar, o próprio servidor repete num modelo adequado à categoria.
            extra = {"betas": [BETA_FALLBACK], "fallbacks": "default"}
        super().__init__(
            cliente or criar_cliente(self.settings),
            self.settings.anthropic_model_id,
            self.settings.anthropic_effort,
            extra,
            modelo_rapido=self.settings.anthropic_modelo_rapido,
            effort_rapido=self.settings.effort_rapido,
        )
