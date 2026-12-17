"""Política de privacidade, exclusão de dados e os retornos que a Meta chama quando alguém
remove o app no Facebook (exigidos no App Review, ARQUITETURA.md etapa 6).

- GET /privacidade e GET /exclusao-de-dados: páginas públicas (só depois de aprovadas:
  PAGINAS_LEGAIS_PUBLICADAS=true).
- POST /conexao/meta/desautorizar: a pessoa removeu o app; a conexão fica desconectada.
- POST /conexao/meta/exclusao: pedido de exclusão; apaga token e acessos e devolve o código.
"""

import base64
import hashlib
import hmac
import html
import json
import logging
import re
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Query
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.config import Settings, get_settings
from agente_trafego.db.models import Conexao, PedidoExclusao, StatusConexao
from agente_trafego.db.session import get_session

log = logging.getLogger(__name__)
router = APIRouter()
Sessao = Annotated[AsyncSession, Depends(get_session)]
Config = Annotated[Settings, Depends(get_settings)]

PASTA = Path(__file__).parent / "paginas"
ESTILO = (
    "body{font-family:system-ui,sans-serif;max-width:44rem;margin:3rem auto;padding:0 1.5rem;"
    "color:#1a1a1a;line-height:1.6}h1{font-size:1.6rem}h2{font-size:1.2rem;margin-top:2rem}"
)


def markdown_simples(texto: str) -> str:
    """Títulos, parágrafos, listas e negrito: o suficiente para as páginas legais."""
    partes, lista = [], False
    for linha in texto.splitlines():
        linha = html.escape(linha.strip())
        linha = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", linha)
        if linha.startswith("- "):
            if not lista:
                partes.append("<ul>")
                lista = True
            partes.append(f"<li>{linha[2:]}</li>")
            continue
        if lista:
            partes.append("</ul>")
            lista = False
        if linha.startswith("## "):
            partes.append(f"<h2>{linha[3:]}</h2>")
        elif linha.startswith("# "):
            partes.append(f"<h1>{linha[2:]}</h1>")
        elif linha:
            partes.append(f"<p>{linha}</p>")
    if lista:
        partes.append("</ul>")
    return "\n".join(partes)


def documento(titulo: str, corpo: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        f'<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(titulo)}</title><style>{ESTILO}</style></head>"
        f"<body>{corpo}</body></html>",
        status_code=status,
    )


NAO_PUBLICADA = documento("Em breve", "<h1>Página em revisão</h1>", status=404)


@router.api_route("/privacidade", methods=["GET", "HEAD"])
async def privacidade(settings: Config):
    if not settings.paginas_legais_publicadas:
        return NAO_PUBLICADA
    texto = (PASTA / "privacidade.md").read_text().replace("{email}", settings.privacidade_email)
    return documento("Política de Privacidade", markdown_simples(texto))


@router.api_route("/exclusao-de-dados", methods=["GET", "HEAD"])
async def exclusao_de_dados(
    session: Sessao, settings: Config, codigo: str | None = Query(None, max_length=32)
):
    if not settings.paginas_legais_publicadas:
        return NAO_PUBLICADA
    status = ""
    if codigo:
        pedido = await session.get(PedidoExclusao, codigo)
        status = (
            f"<p><strong>Pedido {html.escape(codigo)}:</strong> concluído em "
            f"{pedido.recebido_em:%d/%m/%Y}. O token de acesso e a lista de contas foram "
            "apagados.</p>"
            if pedido
            else f"<p>Não encontramos o pedido {html.escape(codigo)}.</p>"
        )
    corpo = (
        "<h1>Exclusão de dados</h1>"
        + status
        + "<p>Ao remover o app Luna Connect no Facebook (Configurações > Integrações "
        "comerciais), apagamos na hora o seu token de acesso e a lista de contas que o seu "
        "Facebook enxergava, e a Meta mostra um código de confirmação.</p>"
        f"<p>Para excluir também as conversas, o que você ensinou ao copiloto e os dados de "
        f"anúncios coletados, escreva para {html.escape(settings.privacidade_email)}. "
        "Atendemos em até 15 dias.</p>"
        '<p><a href="/privacidade">Política de Privacidade</a></p>'
    )
    return documento("Exclusão de dados", corpo)


def ler_signed_request(signed_request: str, segredo: str) -> dict | None:
    """Confere a assinatura HMAC-SHA256 que a Meta faz com a chave secreta do app."""
    try:
        assinatura, carga = signed_request.split(".", 1)

        def b64(s: str) -> bytes:
            return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

        esperado = hmac.new(segredo.encode(), carga.encode(), hashlib.sha256).digest()
        if not segredo or not hmac.compare_digest(b64(assinatura), esperado):
            return None
        dados = json.loads(b64(carga))
    except ValueError:
        return None
    return dados if dados.get("algorithm", "").upper() == "HMAC-SHA256" else None


def _usuario_meta(signed_request: str, settings: Settings) -> str | None:
    dados = ler_signed_request(signed_request, settings.meta_app_secret.get_secret_value())
    return str(dados["user_id"]) if dados and dados.get("user_id") else None


@router.post("/conexao/meta/desautorizar")
async def desautorizar(session: Sessao, settings: Config, signed_request: str = Form(...)):
    usuario_meta = _usuario_meta(signed_request, settings)
    if usuario_meta is None:
        return JSONResponse({"erro": "assinatura inválida"}, status_code=400)
    r = await session.execute(
        update(Conexao)
        .where(Conexao.meta_usuario_id == usuario_meta)
        .values(status=StatusConexao.DESCONECTADA, token_criptografado="")
    )
    await session.commit()
    log.info("app removido no Facebook: %d conexão(ões) desconectada(s)", r.rowcount)
    return {"ok": True}


@router.post("/conexao/meta/exclusao")
async def exclusao(session: Sessao, settings: Config, signed_request: str = Form(...)):
    usuario_meta = _usuario_meta(signed_request, settings)
    if usuario_meta is None:
        return JSONResponse({"erro": "assinatura inválida"}, status_code=400)
    ids = (
        await session.scalars(select(Conexao.id).where(Conexao.meta_usuario_id == usuario_meta))
    ).all()
    if ids:  # os acessos às contas saem junto (chave estrangeira em cascata)
        await session.execute(delete(Conexao).where(Conexao.id.in_(ids)))
    codigo = secrets.token_hex(8)
    session.add(
        PedidoExclusao(codigo=codigo, meta_usuario_id=usuario_meta, conexoes_removidas=len(ids))
    )
    await session.commit()
    log.info("exclusão de dados pedida pela Meta: %d conexão(ões) apagada(s)", len(ids))
    return {
        "url": f"{settings.app_url_publica.rstrip('/')}/exclusao-de-dados?codigo={codigo}",
        "confirmation_code": codigo,
    }
