"""Resposta ao gestor no WhatsApp: passa a mensagem pelo Grafo de Entrada e envia a saída.

Roda em segundo plano, depois de o webhook devolver 200 para a Meta. Abre a própria
sessão de banco: o estado da conversa e o que o gestor confirmar são gravados juntos com
as mensagens enviadas, numa transação só.
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agente_trafego.canais.whatsapp.cliente import ClienteWhatsApp
from agente_trafego.canais.whatsapp.payload import MensagemRecebida
from agente_trafego.canais.whatsapp.transcricao import AudioLongo, Transcritor
from agente_trafego.db.models import DirecaoMensagem, MensagemWhatsApp, Usuario
from agente_trafego.db.repositorios import registrar_mensagem
from agente_trafego.escrita import criativo
from agente_trafego.escrita import lote as lote_criativos
from agente_trafego.grafos.comando.estado import Saida
from agente_trafego.grafos.comando.textos import (
    AUDIO_INAUDIVEL,
    AUDIO_LONGO,
    ERRO,
    NAO_SUPORTADO,
    SO_TEXTO,
    SUSPENSO,
)
from agente_trafego.grafos.entrada.grafo import Contexto, precisa_conectar, processar

log = logging.getLogger(__name__)

MSG_SO_TEXTO = SO_TEXTO
MSG_NAO_SUPORTADO = NAO_SUPORTADO
MSG_ERRO = ERRO
MSG_SUSPENSO = SUSPENSO
TIPOS_TEXTO = {"text", "interactive", "button"}
TIPOS_MIDIA = {"image", "video"}


async def _texto_da_mensagem(
    msg: MensagemRecebida, whatsapp: ClienteWhatsApp, transcritor: Transcritor | None
) -> tuple[str | None, str | None]:
    """(texto para o grafo, resposta pronta quando não há texto)."""
    if msg.tipo in TIPOS_TEXTO:
        return (msg.texto, None) if msg.texto else (None, MSG_NAO_SUPORTADO)
    if msg.tipo == "audio":
        if transcritor is None or not transcritor.disponivel or not msg.midia_id:
            return None, MSG_SO_TEXTO
        try:
            audio, mime = await whatsapp.baixar_midia(msg.midia_id)
            texto = await transcritor.transcrever(audio, mime)
        except AudioLongo:
            return None, AUDIO_LONGO
        except Exception:
            log.exception("falha ao transcrever o áudio %s", msg.wa_message_id)
            texto = None
        if not texto:
            return None, AUDIO_INAUDIVEL
        return texto, None
    return None, MSG_NAO_SUPORTADO


async def responder(
    *,
    msg: MensagemRecebida,
    organizacao_id: uuid.UUID,
    usuario_id: uuid.UUID,
    ctx: Contexto,
    whatsapp: ClienteWhatsApp,
    sessionmaker: async_sessionmaker[AsyncSession],
    transcritor: Transcritor | None = None,
) -> None:
    if hasattr(whatsapp, "lida_e_digitando"):
        await whatsapp.lida_e_digitando(msg.wa_message_id, msg.phone_number_id or None)
    if msg.tipo in TIPOS_MIDIA:  # foto ou vídeo: proposta de anúncio novo
        await _responder_midia(msg, organizacao_id, usuario_id, ctx, whatsapp, sessionmaker)
        return
    texto, pronta = await _texto_da_mensagem(msg, whatsapp, transcritor)
    if pronta is None and msg.tipo == "audio":  # o histórico guarda o que foi entendido
        async with sessionmaker() as session:
            await session.execute(
                update(MensagemWhatsApp)
                .where(MensagemWhatsApp.wa_message_id == msg.wa_message_id)
                .values(conteudo=texto)
            )
            await session.commit()
    espera = getattr(whatsapp, "agrupar", 0)
    if pronta is None and espera and msg.tipo not in {"interactive", "button"}:
        # O gestor costuma escrever em várias mensagens seguidas. Espera um pouco: se
        # chegar outra, a tarefa dela responde por todas; senão, esta junta a rajada.
        await asyncio.sleep(espera)
        async with sessionmaker() as session:
            junto = await _rajada(session, msg, usuario_id)
        if junto is None:
            return
        texto = junto
    async with sessionmaker() as session:
        if pronta is not None:
            saida = Saida([pronta])
        else:
            usuario = await session.scalar(
                select(Usuario).where(
                    Usuario.organizacao_id == organizacao_id, Usuario.id == usuario_id
                )
            )
            saida = await processar(session, usuario, texto, agora=datetime.now(UTC), ctx=ctx)
            if espera and not await _ainda_e_a_ultima(session, msg, usuario_id):
                # O gestor escreveu de novo enquanto a IA pensava: a tarefa da mensagem nova
                # responde por todas. Esta descarta a resposta (e o estado) sem enviar.
                log.info("resposta descartada: chegou mensagem nova (%s)", msg.wa_message_id)
                return
        await _enviar(session, msg, organizacao_id, usuario_id, saida, whatsapp)
        await session.commit()


async def _lote_de_midias(session: AsyncSession, msg: MensagemRecebida,
                          usuario_id: uuid.UUID) -> list[dict] | None:  # fmt: skip
    """Fotos e vídeos que o gestor mandou seguidos, desde a última resposta da IA.

    None quando chegou outra mídia depois desta: a tarefa dela responde pelo lote todo."""
    ultima_saida = await session.scalar(
        select(func.max(MensagemWhatsApp.criado_em)).where(
            MensagemWhatsApp.usuario_id == usuario_id,
            MensagemWhatsApp.direcao == DirecaoMensagem.SAIDA,
        )
    )
    desde = datetime.now(UTC) - timedelta(minutes=60)
    if ultima_saida is not None and ultima_saida > desde:
        desde = ultima_saida
    recebidas = list(await session.scalars(
        select(MensagemWhatsApp).where(
            MensagemWhatsApp.usuario_id == usuario_id,
            MensagemWhatsApp.direcao == DirecaoMensagem.ENTRADA,
            MensagemWhatsApp.tipo.in_(TIPOS_MIDIA),
            MensagemWhatsApp.criado_em > desde,
        ).order_by(MensagemWhatsApp.criado_em, MensagemWhatsApp.wa_message_id)
    ))  # fmt: skip
    if recebidas and recebidas[-1].wa_message_id != msg.wa_message_id:
        return None
    lote = [{"id": m.midia["id"], "tipo": m.tipo, "mime": m.midia.get("mime"),
             "legenda": m.conteudo} for m in recebidas if m.midia and m.midia.get("id")]  # fmt: skip
    return lote or [{"id": msg.midia_id, "tipo": msg.tipo, "mime": msg.mime, "legenda": msg.texto}]


async def _responder_midia(msg, organizacao_id, usuario_id, ctx, whatsapp, sessionmaker) -> None:
    espera = getattr(whatsapp, "agrupar_midia", 0)
    if espera:  # quem manda 30 fotos manda uma por mensagem: espera o lote terminar
        await asyncio.sleep(espera)
    async with sessionmaker() as session:
        lote = await _lote_de_midias(session, msg, usuario_id)
        if lote is None:
            return
        usuario = await session.scalar(
            select(Usuario).where(
                Usuario.organizacao_id == organizacao_id, Usuario.id == usuario_id
            )
        )
        if ctx.whatsapp is None:
            ctx.whatsapp = whatsapp
        try:
            if await precisa_conectar(session, usuario):
                saida = Saida([("Recebi, mas antes preciso que você conecte o Facebook. Me "
                               "manda um oi que eu te passo o botão.")])  # fmt: skip
            elif len(lote) > 1:
                legenda = " ".join(m["legenda"] for m in lote if m.get("legenda")) or None
                saida = await lote_criativos.receber_lote(
                    session, usuario, midias=lote, legenda=legenda, agora=datetime.now(UTC),
                    ctx=ctx,
                )  # fmt: skip
            else:
                m = lote[0]
                saida = await criativo.receber_midia(
                    session, usuario, tipo=m["tipo"], midia_id=m["id"], mime=m["mime"],
                    legenda=m["legenda"], agora=datetime.now(UTC), ctx=ctx,
                )  # fmt: skip
        except Exception:
            log.exception("falha ao receber mídia %s", msg.wa_message_id)
            saida = Saida([MSG_ERRO])
        await _enviar(session, msg, organizacao_id, usuario_id, saida, whatsapp)
        await session.commit()


CARACTERES_POR_SEGUNDO = 40  # ritmo de quem digita rápido no celular
PAUSA_MAXIMA = 7.0


def tempo_digitando(texto: str, minimo: float) -> float:
    """Pausa antes de uma mensagem, proporcional ao tamanho dela, como alguém digitando."""
    return min(PAUSA_MAXIMA, max(minimo, len(texto) / CARACTERES_POR_SEGUNDO))


async def _ainda_e_a_ultima(
    session: AsyncSession, msg: MensagemRecebida, usuario_id: uuid.UUID
) -> bool:
    ultima = await session.scalar(
        select(MensagemWhatsApp.wa_message_id)
        .where(
            MensagemWhatsApp.usuario_id == usuario_id,
            MensagemWhatsApp.direcao == DirecaoMensagem.ENTRADA,
        )
        .order_by(MensagemWhatsApp.criado_em.desc())
        .limit(1)
    )
    return ultima == msg.wa_message_id


async def _rajada(
    session: AsyncSession, msg: MensagemRecebida, usuario_id: uuid.UUID
) -> str | None:
    """Mensagens do gestor ainda sem resposta, juntas. None se chegou outra depois desta."""
    entradas = (
        await session.scalars(
            select(MensagemWhatsApp)
            .where(
                MensagemWhatsApp.usuario_id == usuario_id,
                MensagemWhatsApp.direcao == DirecaoMensagem.ENTRADA,
            )
            .order_by(MensagemWhatsApp.criado_em.desc())
            .limit(10)
        )
    ).all()
    if not entradas or entradas[0].wa_message_id != msg.wa_message_id:
        return None  # há mensagem mais nova: a tarefa dela responde
    ultima_saida = await session.scalar(
        select(func.max(MensagemWhatsApp.criado_em)).where(
            MensagemWhatsApp.usuario_id == usuario_id,
            MensagemWhatsApp.direcao == DirecaoMensagem.SAIDA,
        )
    )
    pendentes = [m.conteudo for m in reversed(entradas)
                 if m.conteudo and (ultima_saida is None or m.criado_em > ultima_saida)]  # fmt: skip
    return "\n\n".join(pendentes) or msg.texto


async def _enviar(
    session: AsyncSession,
    msg: MensagemRecebida,
    organizacao_id: uuid.UUID,
    usuario_id: uuid.UUID,
    saida: Saida,
    whatsapp: ClienteWhatsApp,
) -> None:
    pnid = msg.phone_number_id or None
    intervalo = getattr(whatsapp, "intervalo", 0)
    for i, texto in enumerate(saida.textos):
        ultimo = i == len(saida.textos) - 1
        if i and intervalo:  # uma mensagem por vez: "digitando..." e uma pausa
            if hasattr(whatsapp, "lida_e_digitando"):
                await whatsapp.lida_e_digitando(msg.wa_message_id, pnid)
            await asyncio.sleep(tempo_digitando(texto, intervalo))
        try:
            proprios = saida.botoes_por_texto[i] if saida.botoes_por_texto else None
            if proprios:
                ids = await whatsapp.enviar_botoes(msg.de, texto,
                                                   [(b.id, b.titulo) for b in proprios], pnid)  # fmt: skip
            elif ultimo and saida.link and hasattr(whatsapp, "enviar_link"):
                rotulo, url = saida.link
                ids = await whatsapp.enviar_link(msg.de, texto, rotulo, url, pnid)
            elif ultimo and saida.botoes:
                botoes = [(b.id, b.titulo) for b in saida.botoes]
                ids = await whatsapp.enviar_botoes(msg.de, texto, botoes, pnid)
            else:
                ids = await whatsapp.enviar_texto(msg.de, texto, pnid)
        except Exception:
            log.exception("falha ao enviar resposta para a mensagem %s", msg.wa_message_id)
            return
        for wa_id in ids:
            await registrar_mensagem(
                session, organizacao_id=organizacao_id, usuario_id=usuario_id,
                wa_message_id=wa_id, direcao=DirecaoMensagem.SAIDA, tipo="text", conteudo=texto,
            )  # fmt: skip


async def enviar_e_registrar(
    *,
    msg: MensagemRecebida,
    organizacao_id: uuid.UUID,
    usuario_id: uuid.UUID,
    texto: str,
    whatsapp: ClienteWhatsApp,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with sessionmaker() as session:
        await _enviar(session, msg, organizacao_id, usuario_id, Saida([texto]), whatsapp)
        await session.commit()
