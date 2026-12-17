from types import SimpleNamespace

from agente_trafego.config import Settings
from agente_trafego.llm.anthropic_api import BETA_FALLBACK, ClaudeAnthropic
from agente_trafego.llm.bedrock import ClaudeBedrock
from agente_trafego.llm.fabrica import criar_llm


class FakeMessages:
    def __init__(self):
        self.kwargs = None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(
            stop_reason="end_turn",
            stop_details=None,
            content=[SimpleNamespace(type="text", text="OK")],
            model=kwargs["model"],
            usage=SimpleNamespace(input_tokens=5, output_tokens=1),
        )


def fake_cliente():
    msgs = FakeMessages()
    return SimpleNamespace(beta=SimpleNamespace(messages=msgs)), msgs


def settings(**kw):
    return Settings(_env_file=None, **kw)


def test_padrao_continua_bedrock():
    s = settings()
    assert s.llm_provider == "bedrock"
    assert isinstance(criar_llm(s), ClaudeBedrock)


def test_provedor_anthropic():
    llm = criar_llm(settings(llm_provider="anthropic", anthropic_api_key="sk-teste"))
    assert isinstance(llm, ClaudeAnthropic)
    assert llm.modelo == "claude-opus-5-5"  # sem o prefixo "anthropic." do Bedrock


async def test_anthropic_envia_fallback_no_servidor():
    cliente, msgs = fake_cliente()
    s = settings(llm_provider="anthropic", anthropic_effort="high")
    r = await ClaudeAnthropic(s, cliente=cliente).gerar([{"role": "user", "content": "oi"}])
    assert r.texto == "OK"
    assert msgs.kwargs["model"] == "claude-opus-5-5"
    assert msgs.kwargs["output_config"] == {"effort": "high"}
    assert msgs.kwargs["betas"] == [BETA_FALLBACK]
    assert msgs.kwargs["fallbacks"] == "default"


async def test_anthropic_sem_fallback():
    cliente, msgs = fake_cliente()
    s = settings(llm_provider="anthropic", anthropic_fallbacks=False)
    await ClaudeAnthropic(s, cliente=cliente).gerar([{"role": "user", "content": "oi"}])
    assert "betas" not in msgs.kwargs and "fallbacks" not in msgs.kwargs


async def test_bedrock_nao_envia_parametros_de_fallback_no_servidor():
    cliente, msgs = fake_cliente()
    await ClaudeBedrock(settings(), cliente=cliente).gerar([{"role": "user", "content": "oi"}])
    assert msgs.kwargs["model"] == "anthropic.claude-opus-5-5"
    assert "fallbacks" not in msgs.kwargs  # o Bedrock não aceita; lá o fallback é no SDK


def test_provedor_bedrock_classico_usa_perfis_de_inferencia():
    from agente_trafego.llm.bedrock import ClaudeBedrockClassico

    llm = criar_llm(settings(llm_provider="bedrock_classico"))
    assert isinstance(llm, ClaudeBedrockClassico)
    assert llm.modelo == "us.anthropic.claude-sonnet-4-6"
    assert llm.modelo_rapido == "us.anthropic.claude-sonnet-4-6"
    assert llm.extra == {}  # sem parâmetros de fallback no servidor
