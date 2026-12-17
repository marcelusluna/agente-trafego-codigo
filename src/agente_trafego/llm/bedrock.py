"""Claude via AWS Bedrock, pelo SDK oficial da Anthropic.

- `ClaudeBedrock`: endpoint de mensagens do Bedrock (cliente Mantle), o caminho padrão.
- `ClaudeBedrockClassico`: InvokeModel com perfis de inferência (`us.anthropic...`), para
  contas em que os modelos só estão liberados por esse caminho. Mesma Messages API,
  mesma saída estruturada; sem os parâmetros de fallback no servidor.
"""

from anthropic import (
    AsyncAnthropicBedrock,
    AsyncAnthropicBedrockMantle,
    BetaRefusalFallbackMiddleware,
)

from agente_trafego.config import Settings, get_settings
from agente_trafego.llm.base import LLMRecusou, RespostaLLM
from agente_trafego.llm.claude import ClaudeMensagens

__all__ = ["ClaudeBedrock", "ClaudeBedrockClassico", "LLMRecusou", "RespostaLLM", "criar_cliente"]


def criar_cliente(settings: Settings) -> AsyncAnthropicBedrockMantle:
    middleware = []
    if settings.bedrock_fallback_model_id:
        # O Bedrock não tem fallback no servidor: se o modelo recusar, o SDK repete no fallback.
        middleware.append(
            BetaRefusalFallbackMiddleware([{"model": settings.bedrock_fallback_model_id}])
        )
    return AsyncAnthropicBedrockMantle(
        aws_region=settings.bedrock_regiao,
        aws_profile=settings.bedrock_perfil,
        middleware=middleware or None,
    )


class ClaudeBedrock(ClaudeMensagens):
    def __init__(self, settings: Settings | None = None, cliente=None) -> None:
        self.settings = settings or get_settings()
        super().__init__(
            cliente or criar_cliente(self.settings),
            self.settings.bedrock_model_id,
            self.settings.bedrock_effort,
            modelo_rapido=self.settings.bedrock_modelo_rapido,
            effort_rapido=self.settings.effort_rapido,
        )


class ClaudeBedrockClassico(ClaudeMensagens):
    def __init__(self, settings: Settings | None = None, cliente=None) -> None:
        self.settings = settings or get_settings()
        s = self.settings
        super().__init__(
            cliente
            or AsyncAnthropicBedrock(aws_region=s.bedrock_regiao, aws_profile=s.bedrock_perfil),
            s.bedrock_classico_modelo,
            s.bedrock_effort,
            modelo_rapido=s.bedrock_classico_modelo_rapido,
            effort_rapido=s.effort_rapido,
        )
