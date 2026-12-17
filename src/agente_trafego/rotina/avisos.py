"""Aviso antes do acesso ao Facebook vencer (ARQUITETURA.md, etapa 6).

Avisa com 7 dias e de novo com 1 dia. Dentro da janela de 24 horas depois da última
mensagem do usuário vai texto com botão; fora dela, a mensagem modelo aprovada pela Meta.
Conexão já vencida é marcada como expirada: a próxima mensagem do usuário recebe o botão.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.canais.whatsapp.cliente import ClienteWhatsApp
from agente_trafego.config import Settings
from agente_trafego.db.models import (
    Conexao,
    DirecaoMensagem,
    MensagemWhatsApp,
    StatusConexao,
    Usuario,
)
from agente_trafego.db.repositorios import registrar_mensagem
from agente_trafego.onboarding import ROTULO_BOTAO, criar_link

log = logging.getLogger(__name__)

LIMIARES_DIAS = (7, 1)
JANELA_WHATSAPP = timedelta(hours=24)
MODELO_VENCENDO = "acesso_facebook_vencendo"


@dataclass
class ResultadoAvisos:
    avisados: list[str] = field(default_factory=list)
    vencidos: list[str] = field(default_factory=list)
    falhas: list[str] = field(default_factory=list)


def limiar_atual(restante: timedelta) -> int | None:
    """Menor limiar (em dias) que o tempo restante já alcançou, ou None se ainda falta muito."""
    alcancados = [d for d in LIMIARES_DIAS if restante <= timedelta(days=d)]
    return min(alcancados) if alcancados else None


def precisa_avisar(conexao: Conexao, agora: datetime) -> bool:
    if conexao.expira_em is None or conexao.expira_em <= agora:
        return False
    limiar = limiar_atual(conexao.expira_em - agora)
    if limiar is None:
        return False
    inicio_do_limiar = conexao.expira_em - timedelta(days=limiar)
    return conexao.aviso_vencimento_em is None or conexao.aviso_vencimento_em < inicio_do_limiar


def quando(restante: timedelta) -> str:
    dias = restante.days
    if dias >= 2:
        return f"{dias} dias"
    return "1 dia" if dias == 1 else "menos de 1 dia"


async def _ultima_mensagem_do_usuario(session: AsyncSession, u: Usuario) -> datetime | None:
    return await session.scalar(
        select(func.max(MensagemWhatsApp.criado_em)).where(
            MensagemWhatsApp.organizacao_id == u.organizacao_id,
            MensagemWhatsApp.usuario_id == u.id,
            MensagemWhatsApp.direcao == DirecaoMensagem.ENTRADA,
        )
    )


async def avisar_vencimentos(
    session: AsyncSession,
    whatsapp: ClienteWhatsApp,
    agora: datetime,
    settings: Settings | None = None,
) -> ResultadoAvisos:
    resultado = ResultadoAvisos()
    conexoes = (
        await session.scalars(
            select(Conexao).where(
                Conexao.status == StatusConexao.ATIVA, Conexao.expira_em.is_not(None)
            )
        )
    ).all()
    for conexao in conexoes:
        usuario = await session.scalar(
            select(Usuario).where(
                Usuario.organizacao_id == conexao.organizacao_id,
                Usuario.id == conexao.usuario_id,
            )
        )
        if conexao.expira_em <= agora:
            conexao.status = StatusConexao.EXPIRADA
            resultado.vencidos.append(str(conexao.usuario_id))
            continue
        if usuario is None or not usuario.telefone_whatsapp or not precisa_avisar(conexao, agora):
            continue
        url = await criar_link(session, usuario, agora, settings)
        if url is None:
            continue
        prazo = quando(conexao.expira_em - agora)
        primeiro = usuario.nome.split()[0] if usuario.nome else "Oi"
        try:
            ultima = await _ultima_mensagem_do_usuario(session, usuario)
            if ultima is not None and agora - ultima < JANELA_WHATSAPP:
                texto = (
                    f"{primeiro}, seu acesso ao Facebook vence em {prazo}. Renova pelo botão "
                    "para eu continuar acompanhando suas contas (o link vale 15 minutos)."
                )
                ids = await whatsapp.enviar_link(
                    usuario.telefone_whatsapp, texto, ROTULO_BOTAO, url
                )
            else:
                segredo = parse_qs(urlparse(url).query)["t"][0]
                texto = f"[modelo {MODELO_VENCENDO}] {primeiro}, vence em {prazo}"
                ids = await whatsapp.enviar_modelo(
                    usuario.telefone_whatsapp, MODELO_VENCENDO, [primeiro, prazo], segredo
                )
        except Exception:
            log.exception("aviso de vencimento falhou (usuario=%s)", usuario.id)
            resultado.falhas.append(str(usuario.id))
            continue
        for wa_id in ids:
            await registrar_mensagem(
                session, organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
                wa_message_id=wa_id, direcao=DirecaoMensagem.SAIDA, tipo="text", conteudo=texto,
            )  # fmt: skip
        conexao.aviso_vencimento_em = agora
        resultado.avisados.append(str(usuario.id))
    await session.flush()
    return resultado
