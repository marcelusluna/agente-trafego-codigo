"""Graph API falsa para os testes: responde dentro do `requests` usado pelo SDK.

`rotas(metodo, caminho, params)` devolve `(status, corpo)` ou `(status, corpo,
cabecalhos)`. O caminho chega sem o domínio e sem a versão (ex.: `act_1/campaigns`).
Em POST, os parâmetros vêm do corpo do formulário, como a Meta recebe.
"""

import json
import re
from urllib.parse import parse_qs, urlparse

import requests
from requests.adapters import BaseAdapter

from agente_trafego.config import Settings
from agente_trafego.integracoes.meta.cliente import MetaAPI

VERSAO = re.compile(r"^/v\d+\.\d+/")


class GrafoFalso(BaseAdapter):
    def __init__(self, rotas):
        super().__init__()
        self.rotas, self.chamadas = rotas, []

    def send(self, request, **kwargs):
        url = urlparse(request.url)
        caminho = VERSAO.sub("", url.path)
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        if request.body:
            corpo = request.body if isinstance(request.body, str) else request.body.decode()
            params |= {k: v[0] for k, v in parse_qs(corpo).items()}
        params.pop("access_token", None)
        params.pop("appsecret_proof", None)
        self.chamadas.append((request.method, caminho, params))
        status, corpo, *resto = self.rotas(request.method, caminho, params)
        r = requests.Response()
        r.status_code, r._content, r.url, r.request = (
            status,
            json.dumps(corpo).encode(),
            request.url,
            request,
        )
        r.headers["Content-Type"] = "application/json"
        for k, v in (resto[0] if resto else {}).items():
            r.headers[k] = v if isinstance(v, str) else json.dumps(v)
        return r

    def close(self):
        pass


def api_falsa(rotas, **kw):
    """MetaAPI ligada à Graph falsa. Devolve (api, grafo, esperas registradas)."""
    esperas: list[float] = []
    api = MetaAPI("TOKEN-TESTE", Settings(_env_file=None), dormir=esperas.append, **kw)
    grafo = GrafoFalso(rotas)
    api.session.requests.mount("https://", grafo)
    return api, grafo, esperas


def erro(codigo: int, mensagem: str = "erro", status: int = 400, transitorio: bool = False):
    return status, {
        "error": {
            "message": mensagem,
            "type": "OAuthException",
            "code": codigo,
            "is_transient": transitorio,
            "fbtrace_id": "x",
        }
    }
