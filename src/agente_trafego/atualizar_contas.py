"""Atualizar as contas que o Facebook do usuário enxerga, a pedido dele pelo WhatsApp.

Usa o token já conectado: contas novas que a BM liberou para esse login aparecem sem
reconectar. Se não aparecer nada novo, a IA explica o motivo provável e manda o botão
para conectar de novo (outro login, ou liberar ativos novos).
"""

import logging
from datetime import date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.models import StatusConta, Usuario
from agente_trafego.grafos.comando.estado import Saida
from agente_trafego.integracoes.coleta import coletar_conta
from agente_trafego.integracoes.meta.cliente import ErroMeta, FabricaMeta
from agente_trafego.integracoes.meta.conexao import (
    SemConexaoMeta,
    conectar_meta,
    token_do_usuario,
)
from agente_trafego.onboarding import ROTULO_BOTAO, criar_link
from agente_trafego.seguranca.cripto import Cifrador

log = logging.getLogger(__name__)

DIAS_COLETA_NOVAS = 30
MAX_NOVAS_COLETADAS = 3


async def atualizar_contas(
    session: AsyncSession,
    usuario: Usuario,
    agora: datetime,
    *,
    cifrador: Cifrador,
    fabrica: FabricaMeta,
    hoje: date | None = None,
) -> Saida:
    antes = {c.id for c in await contas_visiveis(session, usuario)}
    try:
        token = await token_do_usuario(session, usuario, cifrador)
        await conectar_meta(
            session, usuario=usuario, token=token, cifrador=cifrador, fabrica_meta=fabrica
        )
    except (ErroMeta, SemConexaoMeta):
        log.warning("atualização de contas falhou (usuario=%s)", usuario.id, exc_info=True)
        return await _com_botao(
            session, usuario, agora,
            "Não consegui atualizar: o acesso ao seu Facebook não está mais valendo. "
            "Conecta de novo pelo botão (o link vale 15 minutos).",
        )  # fmt: skip

    contas = await contas_visiveis(session, usuario)
    novas = [c for c in contas if c.id not in antes]
    if not novas:
        return await _com_botao(
            session, usuario, agora,
            f"Atualizei e não apareceu conta nova: seu Facebook segue enxergando "
            f"{len(contas)} conta(s). Se a conta que você espera não veio, ela ainda não foi "
            "liberada para esse login na BM, ou na conexão você liberou só os ativos que "
            "existiam na época. Nesse caso, conecta de novo pelo botão e libera tudo.",
        )  # fmt: skip

    hoje = hoje or agora.date()
    coletadas = []
    for conta in [c for c in novas if c.status == StatusConta.ATIVA][:MAX_NOVAS_COLETADAS]:
        try:  # savepoint: uma conta com problema não desfaz a atualização nem as outras
            async with session.begin_nested():
                await coletar_conta(
                    session, conta, fabrica(token), dias=DIAS_COLETA_NOVAS, hoje=hoje
                )
            coletadas.append(conta)
        except Exception:
            log.exception("coleta de conta nova falhou (conta=%s)", conta.id)
    nomes = ", ".join(c.nome for c in novas[:5]) + ("..." if len(novas) > 5 else "")
    texto = (
        f"Atualizei. Agora seu Facebook enxerga {len(contas)} conta(s), "
        f"{len(novas)} nova(s): {nomes}."
    )
    if coletadas:
        texto += " Já puxei os números dos últimos 30 dias, pode perguntar."
    return Saida([texto])


async def _com_botao(session: AsyncSession, usuario: Usuario, agora: datetime, texto: str) -> Saida:
    url = await criar_link(session, usuario, agora)
    return Saida([texto], link=(ROTULO_BOTAO, url) if url else None)
