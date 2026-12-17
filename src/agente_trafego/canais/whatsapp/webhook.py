import json
import logging
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agente_trafego.canais.whatsapp.assinatura import assinatura_valida
from agente_trafego.canais.whatsapp.cliente import ClienteWhatsApp, get_whatsapp
from agente_trafego.canais.whatsapp.payload import extrair_mensagens
from agente_trafego.canais.whatsapp.resposta import MSG_SUSPENSO, enviar_e_registrar, responder
from agente_trafego.canais.whatsapp.transcricao import Transcritor, get_transcritor
from agente_trafego.config import Settings, get_settings
from agente_trafego.db.models import DirecaoMensagem, StatusOrganizacao, StatusUsuario
from agente_trafego.db.repositorios import registrar_mensagem, usuario_por_telefone
from agente_trafego.db.session import get_session, get_sessionmaker
from agente_trafego.grafos.entrada.grafo import Contexto, parece_segredo
from agente_trafego.llm.base import LLM
from agente_trafego.llm.fabrica import get_llm
from agente_trafego.onboarding import criar_espaco

log = logging.getLogger(__name__)
router = APIRouter(prefix="/webhook/whatsapp", tags=["whatsapp"])

Config = Annotated[Settings, Depends(get_settings)]


@router.get("", response_class=PlainTextResponse)
async def verificar(
    settings: Config,
    mode: Annotated[str | None, Query(alias="hub.mode")] = None,
    token: Annotated[str | None, Query(alias="hub.verify_token")] = None,
    challenge: Annotated[str | None, Query(alias="hub.challenge")] = None,
) -> str:
    """Handshake feito pela Meta ao cadastrar a URL do webhook."""
    esperado = settings.whatsapp_verify_token.get_secret_value()
    if mode == "subscribe" and esperado and token == esperado and challenge:
        return challenge
    raise HTTPException(status_code=403)


@router.post("")
async def receber(
    request: Request,
    background: BackgroundTasks,
    settings: Config,
    session: Annotated[AsyncSession, Depends(get_session)],
    llm: Annotated[LLM, Depends(get_llm)],
    whatsapp: Annotated[ClienteWhatsApp, Depends(get_whatsapp)],
    sessionmaker: Annotated[async_sessionmaker[AsyncSession], Depends(get_sessionmaker)],
    transcritor: Annotated[Transcritor, Depends(get_transcritor)],
) -> dict:
    corpo = await request.body()
    if not assinatura_valida(
        corpo,
        request.headers.get("X-Hub-Signature-256"),
        settings.whatsapp_app_secret.get_secret_value(),
    ):
        raise HTTPException(status_code=403, detail="assinatura inválida")
    try:
        payload = json.loads(corpo)
    except ValueError:
        raise HTTPException(status_code=400, detail="JSON inválido") from None

    for msg in extrair_mensagens(payload):
        encontrado = await usuario_por_telefone(session, msg.de)
        if encontrado is None:
            if not settings.whatsapp_aceitar_novos:
                # Entrada fechada: não responde (evita custo e não revela o produto).
                log.warning("Mensagem de número não cadastrado (final %s)", msg.de[-4:])
                continue
            # Primeiro contato: ganha um espaço e recebe o botão de conectar o Facebook.
            encontrado = await criar_espaco(session, msg.de, msg.nome)
            log.info("espaço criado para número novo (final %s)", msg.de[-4:])
        usuario, organizacao = encontrado
        nova = await registrar_mensagem(
            session,
            organizacao_id=organizacao.id,
            usuario_id=usuario.id,
            wa_message_id=msg.wa_message_id,
            direcao=DirecaoMensagem.ENTRADA,
            tipo=msg.tipo,
            # Mensagem com cara de token ou chave não é gravada (ARQUITETURA.md, 12.2).
            conteudo=None if msg.texto and parece_segredo(msg.texto) else msg.texto,
            midia={"id": msg.midia_id, "mime": msg.mime}
            if msg.midia_id and msg.tipo in ("image", "video")
            else None,
        )
        if not nova:
            continue  # reenvio da Meta, já processada
        comum = {
            "msg": msg,
            "organizacao_id": organizacao.id,
            "usuario_id": usuario.id,
            "whatsapp": whatsapp,
            "sessionmaker": sessionmaker,
        }
        ativo = (
            organizacao.status == StatusOrganizacao.ATIVO and usuario.status == StatusUsuario.ATIVO
        )
        if not ativo:
            background.add_task(enviar_e_registrar, texto=MSG_SUSPENSO, **comum)
        else:
            ctx = Contexto(
                llm=llm,
                base=getattr(request.app.state, "conhecimento", None),
                # Em desenvolvimento a IA pode citar playbooks ainda em rascunho, marcados.
                usar_rascunhos=settings.app_env != "prod",
                whatsapp=whatsapp,
            )
            background.add_task(responder, ctx=ctx, transcritor=transcritor, **comum)
    await session.commit()
    # A Meta só precisa do 200 rápido; a resposta ao usuário sai em segundo plano.
    return {"status": "ok"}
