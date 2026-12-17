"""Login do Facebook para Empresas: monta o endereço do login e troca o código pelo token.

O token volta do Facebook direto para o servidor (nunca passa pelo WhatsApp nem pelo
navegador do usuário depois da troca) e é trocado por um de longa duração (~60 dias).
"""

from urllib.parse import urlencode

import httpx

from agente_trafego.config import Settings
from agente_trafego.integracoes.meta.cliente import ErroMeta

ESCOPOS = "ads_read,ads_management,business_management"


def url_retorno(s: Settings) -> str:
    return f"{s.app_url_publica.rstrip('/')}/conexao/meta/retorno"


def url_login(s: Settings, estado: str) -> str:
    params = {"client_id": s.meta_app_id, "redirect_uri": url_retorno(s), "state": estado,
              "response_type": "code"}  # fmt: skip
    if s.meta_login_config_id:  # Login do Facebook para Empresas
        params |= {"config_id": s.meta_login_config_id, "override_default_response_type": "true"}
    else:
        params["scope"] = ESCOPOS
    return f"https://www.facebook.com/{s.meta_graph_version}/dialog/oauth?{urlencode(params)}"


async def _token(http: httpx.AsyncClient, s: Settings, params: dict) -> str:
    r = await http.get(
        f"https://graph.facebook.com/{s.meta_graph_version}/oauth/access_token",
        params={
            "client_id": s.meta_app_id,
            "client_secret": s.meta_app_secret.get_secret_value(),
            **params,
        },
    )
    dados = r.json() if r.content else {}
    if r.status_code != 200 or "access_token" not in dados:
        erro = (dados.get("error") or {}) if isinstance(dados, dict) else {}
        raise ErroMeta(erro.get("message") or f"troca de token recusada ({r.status_code})",
                       codigo=erro.get("code"))  # fmt: skip
    return dados["access_token"]


async def trocar_codigo(s: Settings, codigo: str, http: httpx.AsyncClient | None = None) -> str:
    """Código do login -> token do usuário de longa duração."""
    async with http or httpx.AsyncClient(timeout=20) as cliente:
        curto = await _token(cliente, s, {"redirect_uri": url_retorno(s), "code": codigo})
        return await _token(cliente, s, {"grant_type": "fb_exchange_token",
                                         "fb_exchange_token": curto})  # fmt: skip
