"""Funil de entrada (ARQUITETURA.md, etapa 6): quem entrou, conectou e recebeu o primeiro
resumo, e quanto tempo levou. Na AWS: deploy/rodar.sh python -m agente_trafego.rotina.funil
"""

import argparse
import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.models import (
    Conexao,
    DirecaoMensagem,
    MensagemWhatsApp,
    Plataforma,
    Usuario,
)
from agente_trafego.db.session import get_sessionmaker


@dataclass
class Linha:
    nome: str
    telefone: str
    entrou: datetime | None
    conectou: datetime | None
    resumo: datetime | None

    @property
    def etapa(self) -> str:
        if self.resumo:
            return "recebeu o resumo"
        if self.conectou:
            return "conectou, sem resumo"
        return "entrou, sem conectar" if self.entrou else "sem mensagem"


def mascarar(telefone: str | None) -> str:
    t = telefone or ""
    return f"{t[:4]}****{t[-4:]}" if len(t) > 8 else "****"


def minutos(a: datetime | None, b: datetime | None) -> float | None:
    return (b - a).total_seconds() / 60 if a and b else None


async def levantar(session: AsyncSession, desde: datetime) -> list[Linha]:
    primeira = (
        select(MensagemWhatsApp.usuario_id, func.min(MensagemWhatsApp.criado_em).label("em"))
        .where(MensagemWhatsApp.direcao == DirecaoMensagem.ENTRADA)
        .group_by(MensagemWhatsApp.usuario_id)
        .subquery()
    )
    linhas = (
        await session.execute(
            select(Usuario, primeira.c.em, Conexao.criado_em, Conexao.boas_vindas_em)
            .outerjoin(primeira, primeira.c.usuario_id == Usuario.id)
            .outerjoin(
                Conexao,
                (Conexao.usuario_id == Usuario.id) & (Conexao.plataforma == Plataforma.META),
            )
            .where(Usuario.criado_em >= desde)
            .order_by(Usuario.criado_em)
        )
    ).all()
    return [
        Linha(u.nome or "?", mascarar(u.telefone_whatsapp), entrou, conectou, resumo)
        for u, entrou, conectou, resumo in linhas
    ]


def relatorio(linhas: list[Linha], dias: int) -> str:
    total = len(linhas)
    conectaram = [x for x in linhas if x.conectou]
    resumo = [x for x in linhas if x.resumo]
    tempos = sorted(t for x in resumo if (t := minutos(x.entrou, x.resumo)) is not None)
    mediana = f"{tempos[len(tempos) // 2]:.1f} min" if tempos else "sem dados"

    def pct(n: int) -> str:
        return f"{n} ({n / total:.0%})" if total else "0"

    saida = [
        f"Funil dos últimos {dias} dias",
        f"Entraram: {total}",
        f"Conectaram o Facebook: {pct(len(conectaram))}",
        f"Receberam o primeiro resumo: {pct(len(resumo))}",
        f"Tempo da primeira mensagem ao resumo (mediana): {mediana}",
    ]
    parados = [x for x in linhas if not x.resumo]
    if parados:
        saida.append("\nParados no meio:")
        saida += [f"  {x.nome} ({x.telefone}): {x.etapa}" for x in parados]
    return "\n".join(saida)


async def main(dias: int) -> None:
    async with get_sessionmaker()() as session:
        linhas = await levantar(session, datetime.now(UTC) - timedelta(days=dias))
    print(relatorio(linhas, dias))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--dias", type=int, default=30)
    asyncio.run(main(p.parse_args().dias))
