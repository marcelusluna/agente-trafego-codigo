import hashlib
import hmac
import json

import httpx
import pytest

from agente_trafego import telefone
from agente_trafego.canais.whatsapp.assinatura import assinatura_valida
from agente_trafego.canais.whatsapp.cliente import WhatsAppCloudAPI, dividir_texto
from agente_trafego.canais.whatsapp.payload import extrair_mensagens
from agente_trafego.config import Settings


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        ("+55 (11) 99999-8888", ["5511999998888", "551199998888"]),
        ("551199998888", ["551199998888", "5511999998888"]),
        ("551133334444", ["551133334444"]),  # fixo: sem variante
        ("14155550123", ["14155550123"]),  # fora do Brasil
    ],
)
def test_variantes_telefone(entrada, esperado):
    assert telefone.variantes(entrada) == esperado


def test_dividir_texto_respeita_limite_e_nao_perde_conteudo():
    texto = ("linha de teste " * 20 + "\n") * 30
    partes = dividir_texto(texto, limite=500)
    assert all(len(p) <= 500 for p in partes)
    assert " ".join(partes).split() == texto.split()


def test_assinatura():
    corpo = b'{"a":1}'
    sig = "sha256=" + hmac.new(b"segredo", corpo, hashlib.sha256).hexdigest()
    assert assinatura_valida(corpo, sig, "segredo")
    assert not assinatura_valida(corpo, sig, "outro")
    assert not assinatura_valida(corpo + b" ", sig, "segredo")
    assert not assinatura_valida(corpo, None, "segredo")
    assert not assinatura_valida(corpo, sig, "")  # sem segredo configurado, recusa tudo


def test_extrair_ignora_status_e_le_legenda():
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {"field": "messages", "value": {"statuses": [{"id": "x"}]}},
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": "PN"},
                            "messages": [
                                {
                                    "id": "wamid.1",
                                    "from": "5511999998888",
                                    "type": "image",
                                    "image": {"id": "m1", "caption": "Cliente X, campanha Y"},
                                }
                            ],
                        },
                    },
                ]
            }
        ],
    }
    [m] = extrair_mensagens(payload)
    assert (m.tipo, m.texto, m.phone_number_id) == ("image", "Cliente X, campanha Y", "PN")


async def test_cliente_cloud_api_monta_requisicao():
    chamadas = []

    def handler(req: httpx.Request) -> httpx.Response:
        chamadas.append(req)
        return httpx.Response(200, json={"messages": [{"id": f"wamid.out{len(chamadas)}"}]})

    s = Settings(
        _env_file=None,
        whatsapp_access_token="tok",
        whatsapp_phone_number_id="PADRAO",
        whatsapp_graph_version="v23.0",
    )
    api = WhatsAppCloudAPI(s, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    ids = await api.enviar_texto("5511999998888", "a" * 5000, "PN")
    assert ids == ["wamid.out1", "wamid.out2"]  # dividiu em duas mensagens
    req = chamadas[0]
    assert str(req.url) == "https://graph.facebook.com/v23.0/PN/messages"
    assert req.headers["Authorization"] == "Bearer tok"
    body = json.loads(req.content)
    assert body["to"] == "5511999998888" and body["type"] == "text"


async def test_botao_de_link_vai_como_cta_url():
    corpos = []

    def handler(req: httpx.Request) -> httpx.Response:
        corpos.append(json.loads(req.content))
        return httpx.Response(200, json={"messages": [{"id": "wamid.x"}]})

    s = Settings(_env_file=None, whatsapp_access_token="tok", whatsapp_phone_number_id="PN")
    api = WhatsAppCloudAPI(s, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await api.enviar_link("5511999998888", "Conecta aqui.", "Conectar Facebook", "https://x/y")
    i = corpos[-1]["interactive"]
    assert corpos[-1]["type"] == "interactive" and i["type"] == "cta_url"
    assert i["body"]["text"] == "Conecta aqui."
    assert i["action"]["parameters"] == {"display_text": "Conectar Facebook", "url": "https://x/y"}


def test_nome_do_perfil_vem_no_payload():
    from agente_trafego.canais.whatsapp.payload import extrair_mensagens

    p = {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages",
         "value": {"metadata": {"phone_number_id": "PN"},
                   "contacts": [{"wa_id": "5511", "profile": {"name": "Bruno"}}],
                   "messages": [{"id": "m1", "from": "5511", "type": "text",
                                 "text": {"body": "oi"}}]}}]}]}  # fmt: skip
    assert extrair_mensagens(p)[0].nome == "Bruno"
