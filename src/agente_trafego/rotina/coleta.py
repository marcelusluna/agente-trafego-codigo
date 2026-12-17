"""Coleta diária automática (rotina das 6h).

1. Para cada conexão ativa, refaz a lista de contas que o Facebook do usuário enxerga.
   Conta nova é coletada com 30 dias e, se o usuário falou com a IA nas últimas 24 h,
   ele recebe um aviso; fora da janela entra em silêncio.
2. Coleta os últimos 3 dias de cada conta ativa (a Meta ainda ajusta conversões dos
   dias anteriores), uma vez por conta, com o token de quem a enxerga.
3. Quebras e notas de relevância (as consultas mais pesadas) só às segundas.

Só leitura na Meta. Uma conta com erro não derruba as outras.
"""

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.canais.whatsapp.cliente import ClienteWhatsApp
from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.models import (
    AcessoConta,
    Conexao,
    ContaAnuncio,
    DirecaoMensagem,
    Plataforma,
    StatusConexao,
    StatusConta,
    Usuario,
)
from agente_trafego.db.repositorios import registrar_mensagem
from agente_trafego.integracoes.coleta import coletar_conta
from agente_trafego.integracoes.meta.cliente import ErroMeta, FabricaMeta
from agente_trafego.integracoes.meta.conexao import (
    SemConexaoMeta,
    conectar_meta,
    contexto_cripto,
    token_da_conta,
)
from agente_trafego.rotina.avisos import JANELA_WHATSAPP, _ultima_mensagem_do_usuario
from agente_trafego.seguranca.cripto import Cifrador

log = logging.getLogger(__name__)

DIAS_DIARIO = 3
DIAS_CONTA_NOVA = 30
DIA_DAS_QUEBRAS = 0  # segunda-feira


@dataclass
class ResultadoColeta:
    contas_coletadas: int = 0
    contas_com_erro: int = 0
    contas_novas: int = 0
    conexoes_expiradas: int = 0
    avisos_enviados: int = 0
    segundos: float = 0.0
    erros: list[str] = field(default_factory=list)

    @property
    def alarme(self) -> bool:
        total = self.contas_coletadas + self.contas_com_erro
        return total > 0 and self.contas_com_erro * 2 > total


async def _atualizar_acessos(
    session: AsyncSession, conexao: Conexao, cifrador: Cifrador, fabrica: FabricaMeta,
    resultado: ResultadoColeta,
) -> tuple[Usuario | None, list[ContaAnuncio]]:  # fmt: skip
    usuario = await session.scalar(
        select(Usuario).where(
            Usuario.organizacao_id == conexao.organizacao_id, Usuario.id == conexao.usuario_id
        )
    )
    if usuario is None:
        return None, []
    antes = {c.id for c in await contas_visiveis(session, usuario)}
    try:
        async with session.begin_nested():
            token = await cifrador.decifrar(
                conexao.token_criptografado,
                contexto_cripto(conexao.organizacao_id, Plataforma.META),
            )
            await conectar_meta(session, usuario=usuario, token=token, cifrador=cifrador,
                                fabrica_meta=fabrica)  # fmt: skip
    except ErroMeta as e:
        if e.token_invalido:
            conexao.status = StatusConexao.EXPIRADA
            resultado.conexoes_expiradas += 1
        else:
            log.warning("atualizar acessos falhou (usuario=%s): %s", usuario.id, e)
        return usuario, []
    except SemConexaoMeta:
        return usuario, []
    novas = [c for c in await contas_visiveis(session, usuario) if c.id not in antes]
    return usuario, novas


async def _avisar_novas(
    session: AsyncSession, whatsapp: ClienteWhatsApp, usuario: Usuario,
    novas: list[ContaAnuncio], agora: datetime,
) -> bool:  # fmt: skip
    if not usuario.telefone_whatsapp:
        return False
    ultima = await _ultima_mensagem_do_usuario(session, usuario)
    if ultima is None or agora - ultima >= JANELA_WHATSAPP:
        return False
    nomes = ", ".join(c.nome for c in novas[:5]) + ("..." if len(novas) > 5 else "")
    inicio = (
        f"Apareceram {len(novas)} contas novas pra você: "
        if len(novas) > 1
        else "Apareceu conta nova pra você: "
    )
    texto = f"{inicio}{nomes}. Já puxei os números dos últimos 30 dias, pode perguntar."
    try:
        ids = await whatsapp.enviar_texto(usuario.telefone_whatsapp, texto)
    except Exception:
        log.exception("aviso de conta nova falhou (usuario=%s)", usuario.id)
        return False
    for wa_id in ids:
        await registrar_mensagem(
            session, organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
            wa_message_id=wa_id, direcao=DirecaoMensagem.SAIDA, tipo="text", conteudo=texto,
        )  # fmt: skip
    return True


async def coleta_diaria(
    session: AsyncSession,
    *,
    cifrador: Cifrador,
    fabrica: FabricaMeta,
    whatsapp: ClienteWhatsApp,
    agora: datetime,
    pausa: float = 2.0,
) -> ResultadoColeta:
    inicio = datetime.now(agora.tzinfo)
    resultado = ResultadoColeta()
    hoje = agora.date()
    semanal = agora.weekday() == DIA_DAS_QUEBRAS

    # 1. Acessos de cada conexão ativa e contas novas
    conexoes = (
        await session.scalars(
            select(Conexao).where(
                Conexao.plataforma == Plataforma.META, Conexao.status == StatusConexao.ATIVA
            )
        )
    ).all()
    novas_por_usuario: dict[uuid.UUID, tuple[Usuario, list[ContaAnuncio]]] = {}
    for conexao in conexoes:
        usuario, novas = await _atualizar_acessos(session, conexao, cifrador, fabrica, resultado)
        await session.commit()
        if usuario is not None and novas:
            novas_por_usuario[usuario.id] = (usuario, novas)
    ids_novas = {c.id for _, novas in novas_por_usuario.values() for c in novas}
    resultado.contas_novas = len(ids_novas)

    # 2. Uma coleta por conta ativa que alguém com conexão ativa enxerga
    com_acesso = exists().where(
        AcessoConta.organizacao_id == ContaAnuncio.organizacao_id,
        AcessoConta.conta_id == ContaAnuncio.id,
        AcessoConta.conexao_id == Conexao.id,
        Conexao.organizacao_id == AcessoConta.organizacao_id,
        Conexao.status == StatusConexao.ATIVA,
    )
    ids = (
        await session.execute(
            select(ContaAnuncio.id, ContaAnuncio.conta_externa_id).where(
                ContaAnuncio.status == StatusConta.ATIVA, com_acesso
            )
        )
    ).all()
    coletadas: set[uuid.UUID] = set()
    for i, (conta_id, externo) in enumerate(ids):
        nova = conta_id in ids_novas
        try:  # recarrega a cada volta: um erro anterior pode ter expirado os objetos
            conta = await session.get(ContaAnuncio, conta_id, populate_existing=True)
            token = await token_da_conta(session, conta, cifrador)
            async with session.begin_nested():
                await coletar_conta(
                    session, conta, fabrica(token),
                    dias=DIAS_CONTA_NOVA if nova else DIAS_DIARIO,
                    hoje=hoje, quebras=semanal or nova,
                )  # fmt: skip
            await session.commit()
            resultado.contas_coletadas += 1
            coletadas.add(conta_id)
        except Exception as e:
            resultado.contas_com_erro += 1
            resultado.erros.append(f"{externo}: {type(e).__name__}")
            log.warning("coleta diária falhou (conta=%s)", externo, exc_info=True)
        if pausa and i < len(ids) - 1:
            await asyncio.sleep(pausa)

    # 3. Aviso de contas novas (só dentro da janela de 24 h)
    for usuario, novas in novas_por_usuario.values():
        prontas = [c for c in novas if c.id in coletadas]
        if prontas and await _avisar_novas(session, whatsapp, usuario, prontas, agora):
            resultado.avisos_enviados += 1
    await session.commit()

    resultado.segundos = (datetime.now(agora.tzinfo) - inicio).total_seconds()
    nivel = logging.ERROR if resultado.alarme else logging.INFO
    log.log(nivel, "coleta diária: coletadas=%d erros=%d novas=%d expiradas=%d avisos=%d "
            "semanal=%s tempo=%.0fs", resultado.contas_coletadas, resultado.contas_com_erro,
            resultado.contas_novas, resultado.conexoes_expiradas, resultado.avisos_enviados,
            semanal, resultado.segundos)  # fmt: skip
    return resultado
