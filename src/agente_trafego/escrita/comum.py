"""Peças comuns a toda escrita na Meta: estado da conversa, desligamento de emergência,
dependências, trava por conta e mensagens de recusa."""

import copy
import hashlib
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from agente_trafego.config import get_settings
from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.models import ContaAnuncio, Conversa, StatusConta, Usuario
from agente_trafego.integracoes.meta.cliente import get_fabrica_meta
from agente_trafego.seguranca.cripto import get_cifrador

VALIDADE = timedelta(minutes=15)

DESLIGADA = ("Por enquanto não estou mexendo nas contas por aqui, só analisando. "
             "Não mudei nada.")  # fmt: skip
SO_CONSULTA = ("Seu acesso aqui é de consulta, então não mexo na conta pelo seu pedido. "
               "Quem cuida da conta pode pedir.")  # fmt: skip


def marcar(
    conversa: Conversa, pend: dict[str, Any] | None, agora: datetime,
    validade: timedelta = VALIDADE,
) -> None:  # fmt: skip
    # Cópia + flag: o dicionário é alterado no lugar, e o JSONB não percebe isso sozinho.
    conversa.pendente = copy.deepcopy(pend) if pend else None
    flag_modified(conversa, "pendente")
    conversa.pendente_ate = agora + validade if pend else None


def escrita_ativa(ctx) -> bool:
    if ctx is not None and ctx.escrita_ativa is not None:
        return ctx.escrita_ativa
    return get_settings().meta_escrita_ativa


def deps(ctx):
    cifrador = (ctx.cifrador if ctx is not None else None) or get_cifrador()
    fabrica = (ctx.fabrica if ctx is not None else None) or get_fabrica_meta()
    return cifrador, fabrica


def numero_trava(conta_externa: str) -> int:
    """Número da trava da conta, o mesmo em qualquer espaço que enxergue a conta."""
    return int.from_bytes(hashlib.sha256(f"meta:{conta_externa}".encode()).digest()[:8],
                          "big", signed=True)  # fmt: skip


async def travar_conta(session: AsyncSession, conta: ContaAnuncio) -> None:
    """Uma ação por vez na conta, mesmo vinda de outro gestor que a enxerga."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"),
                          {"k": numero_trava(conta.conta_externa_id)})  # fmt: skip


async def contas_ativas(session: AsyncSession, usuario: Usuario) -> list[ContaAnuncio]:
    contas = await contas_visiveis(session, usuario)
    return sorted([c for c in contas if c.status == StatusConta.ATIVA], key=lambda c: c.nome)


async def conta_ativa(
    session: AsyncSession, usuario: Usuario, conta_id: str
) -> ContaAnuncio | None:
    return next((c for c in await contas_ativas(session, usuario) if str(c.id) == conta_id), None)


def link_gerenciador(conta_externa: str, nivel: str, objeto_id: str) -> str:
    aba = {"anuncio": "ads", "conjunto": "adsets", "campanha": "campaigns"}[nivel]
    chave = {"anuncio": "ad", "conjunto": "adset", "campanha": "campaign"}[nivel]
    return (f"https://adsmanager.facebook.com/adsmanager/manage/{aba}?act={conta_externa}"
            f"&selected_{chave}_ids={objeto_id}")  # fmt: skip
