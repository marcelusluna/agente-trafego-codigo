"""Rotina diária. Na AWS roda como tarefa avulsa do ECS, agendada pelo EventBridge:

python -m agente_trafego.rotina
"""

import asyncio
import logging
from datetime import UTC, datetime

from agente_trafego.canais.whatsapp.cliente import get_whatsapp
from agente_trafego.db.session import get_sessionmaker
from agente_trafego.integracoes.meta.cliente import get_fabrica_meta
from agente_trafego.rotina.avisos import avisar_vencimentos
from agente_trafego.rotina.coleta import coleta_diaria
from agente_trafego.seguranca.cripto import get_cifrador

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("rotina")


async def resumo() -> None:
    from agente_trafego.resumo.envio import enviar_resumos

    async with get_sessionmaker()() as session:
        r = await enviar_resumos(session, get_whatsapp(), datetime.now(UTC))
        log.info("resumo da manhã: enviados=%d modelos=%d adiados=%d falhas=%d",
                 len(r.enviados), len(r.modelos), len(r.adiados), len(r.falhas))  # fmt: skip


async def semana() -> None:
    from agente_trafego.resumo.semanal import enviar_semanais

    async with get_sessionmaker()() as session:
        r = await enviar_semanais(session, get_whatsapp(), datetime.now(UTC))
        log.info("resumo semanal: enviados=%d modelos=%d falhas=%d",
                 len(r.enviados), len(r.modelos), len(r.falhas))  # fmt: skip


async def previa_semana(telefone: str) -> None:
    """Mostra no log o resumo semanal de um dono, sem enviar nada nem gravar."""
    from sqlalchemy import select

    from agente_trafego.db.models import Usuario
    from agente_trafego.resumo.semanal import montar

    async with get_sessionmaker()() as session:
        u = await session.scalar(select(Usuario).where(Usuario.telefone_whatsapp == telefone))
        partes = await montar(session, u, datetime.now(UTC)) if u else None
        for texto in partes or ["(sem time: o resumo semanal não seria enviado)"]:
            log.info("PRÉVIA SEMANA >>>\n%s", texto)
        await session.rollback()


async def previa(telefone: str) -> None:
    """Mostra no log o resumo de hoje de um gestor, sem enviar nada nem gravar."""
    from sqlalchemy import select

    from agente_trafego.db.models import Usuario
    from agente_trafego.resumo.envio import _primeiro, montar
    from agente_trafego.resumo.texto import mensagens

    async with get_sessionmaker()() as session:
        u = await session.scalar(select(Usuario).where(Usuario.telefone_whatsapp == telefone))
        if u is None:
            log.info("prévia: usuário não encontrado")
            return
        itens, n, resultado = await montar(session, u, datetime.now(UTC))
        for texto, botoes in mensagens(_primeiro(u), [i.para_json() for i in itens], n, resultado):
            log.info("PRÉVIA >>>\n%s\n[botões: %s]", texto, ", ".join(b.titulo for b in botoes))
        await session.rollback()


async def main() -> None:
    whatsapp = get_whatsapp()
    async with get_sessionmaker()() as session:
        r = await avisar_vencimentos(session, whatsapp, datetime.now(UTC))
        await session.commit()
        log.info("avisos de vencimento: avisados=%d vencidos=%d falhas=%d",
                 len(r.avisados), len(r.vencidos), len(r.falhas))  # fmt: skip
        await coleta_diaria(session, cifrador=get_cifrador(), fabrica=get_fabrica_meta(),
                            whatsapp=whatsapp, agora=datetime.now(UTC))  # fmt: skip


if __name__ == "__main__":
    import sys

    if sys.argv[1:2] == ["resumo"]:
        asyncio.run(resumo())
    elif sys.argv[1:2] == ["semana"]:
        asyncio.run(semana())
    elif sys.argv[1:2] == ["previa-semana"]:
        asyncio.run(previa_semana(sys.argv[2]))
    elif sys.argv[1:2] == ["previa"]:
        asyncio.run(previa(sys.argv[2]))
    else:
        asyncio.run(main())
