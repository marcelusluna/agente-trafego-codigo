from types import SimpleNamespace

import pytest

from agente_trafego.config import Settings
from agente_trafego.llm.bedrock import ClaudeBedrock, LLMRecusou, criar_cliente


class FakeMessages:
    def __init__(self, resp):
        self.resp = resp
        self.kwargs = None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        return self.resp


def fake_cliente(resp):
    msgs = FakeMessages(resp)
    return SimpleNamespace(beta=SimpleNamespace(messages=msgs)), msgs


def resposta(stop_reason="end_turn", texto="OK"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        stop_details=None,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=texto),
        ],
        model="anthropic.claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=10, output_tokens=3),
    )


SETTINGS = Settings(_env_file=None, aws_region="us-east-1", bedrock_effort="low")


async def test_gerar_monta_requisicao_e_extrai_texto():
    cliente, msgs = fake_cliente(resposta())
    llm = ClaudeBedrock(SETTINGS, cliente=cliente)
    r = await llm.gerar([{"role": "user", "content": "oi"}], system="sistema")
    assert r.texto == "OK"
    assert r.tokens_entrada == 10
    assert msgs.kwargs["model"] == "anthropic.claude-opus-5-5"
    assert msgs.kwargs["output_config"] == {"effort": "low"}
    assert msgs.kwargs["system"] == "sistema"
    assert "thinking" not in msgs.kwargs  # Opus 5.5 rejeita thinking desabilitado


async def test_recusa_vira_excecao():
    cliente, _ = fake_cliente(resposta(stop_reason="refusal", texto=""))
    with pytest.raises(LLMRecusou):
        await ClaudeBedrock(SETTINGS, cliente=cliente).gerar([{"role": "user", "content": "x"}])


def test_cliente_real_constroi_sem_rede():
    c = criar_cliente(SETTINGS.model_copy(update={"aws_profile": None}))
    assert "bedrock-mantle.us-east-1" in str(c.base_url)
