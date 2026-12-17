"""Gravação dos dados coletados das plataformas (estrutura, métricas, textos, sinais e
alterações). ARQUITETURA.md, seções 11.2 e 14.

Tudo por upsert com chave natural (id externo dentro da conta, objeto + dia etc.):
rodar a mesma coleta duas vezes atualiza os valores e não duplica linhas. Toda função
recebe a `ContaAnuncio` e grava com o `organizacao_id` dela; as FKs compostas impedem
ligar dados a outra organização.
"""

import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.models import (
    AlteracaoConta,
    ContaAnuncio,
    CriativoAnuncio,
    MetricaDiaria,
    MetricaSegmentada,
    ObjetoAnuncio,
    SinalRastreamento,
    TipoObjetoAnuncio,
)
from agente_trafego.integracoes import base

LOTE = 500  # linhas por comando (o asyncpg aceita até 32767 parâmetros)
ORDEM = [TipoObjetoAnuncio.CAMPANHA, TipoObjetoAnuncio.CONJUNTO, TipoObjetoAnuncio.ANUNCIO]


def _lotes(linhas: Sequence[dict[str, Any]]) -> Iterable[Sequence[dict[str, Any]]]:
    for i in range(0, len(linhas), LOTE):
        yield linhas[i : i + LOTE]


async def mapa_objetos(session: AsyncSession, conta: ContaAnuncio) -> dict[str, uuid.UUID]:
    """id externo -> id interno de todos os objetos já gravados da conta."""
    r = await session.execute(
        select(ObjetoAnuncio.externo_id, ObjetoAnuncio.id).where(
            ObjetoAnuncio.organizacao_id == conta.organizacao_id,
            ObjetoAnuncio.conta_id == conta.id,
        )
    )
    return {externo: id_ for externo, id_ in r.all()}


async def gravar_objetos(
    session: AsyncSession,
    conta: ContaAnuncio,
    objetos: Sequence[base.ObjetoAnuncioDados],
    *,
    sobrescrever: bool = True,
) -> dict[str, uuid.UUID]:
    """Grava campanhas, depois conjuntos, depois anúncios, ligando cada um ao pai.

    Com `sobrescrever=False`, só cria o que ainda não existe (usado para registrar
    objetos apagados que aparecem nas métricas, sem estragar os dados de quem existe).
    Devolve o mapa id externo -> id interno atualizado.
    """
    mapa = await mapa_objetos(session, conta)
    for tipo in ORDEM:
        linhas = [
            {
                "id": uuid.uuid4(),
                "organizacao_id": conta.organizacao_id,
                "conta_id": conta.id,
                "tipo": tipo,
                "externo_id": o.externo_id,
                "pai_id": mapa.get(o.pai_externo_id) if o.pai_externo_id else None,
                "nome": o.nome[:400],
                "status": o.status[:40],
                "orcamento": o.orcamento,
                "detalhes": o.detalhes,
            }
            for o in objetos
            if o.tipo.value == tipo.value
        ]
        for lote in _lotes(linhas):
            stmt = insert(ObjetoAnuncio).values(list(lote))
            if sobrescrever:
                stmt = stmt.on_conflict_do_update(
                    constraint="uq_objetos_anuncio_conta_id_externo_id",
                    set_={
                        "nome": stmt.excluded.nome,
                        "status": stmt.excluded.status,
                        "orcamento": stmt.excluded.orcamento,
                        "detalhes": stmt.excluded.detalhes,
                        "pai_id": func.coalesce(stmt.excluded.pai_id, ObjetoAnuncio.pai_id),
                        "atualizado_em": func.now(),
                    },
                )
            else:
                stmt = stmt.on_conflict_do_nothing(
                    constraint="uq_objetos_anuncio_conta_id_externo_id"
                )
            await session.execute(stmt)
        mapa = await mapa_objetos(session, conta)
    return mapa


async def gravar_criativos(
    session: AsyncSession,
    conta: ContaAnuncio,
    criativos: Sequence[base.CriativoDados],
    mapa: dict[str, uuid.UUID],
) -> int:
    linhas = [
        {
            "objeto_id": mapa[c.anuncio_externo_id],
            "organizacao_id": conta.organizacao_id,
            "criativo_externo_id": c.criativo_externo_id,
            "texto_principal": c.texto_principal,
            "titulo": c.titulo,
            "descricao": c.descricao,
            "chamada": (c.chamada or None) and c.chamada[:64],
            "tipo_midia": (c.tipo_midia or None) and c.tipo_midia[:32],
            "midia_ref": c.midia_ref,
        }
        for c in criativos
        if c.anuncio_externo_id in mapa
    ]
    for lote in _lotes(linhas):
        stmt = insert(CriativoAnuncio).values(list(lote))
        campos = [k for k in lote[0] if k not in ("objeto_id", "organizacao_id")]
        stmt = stmt.on_conflict_do_update(
            index_elements=["objeto_id"],
            set_={**{k: stmt.excluded[k] for k in campos}, "atualizado_em": func.now()},
        )
        await session.execute(stmt)
    return len(linhas)


def _objetos_das_metricas(metricas: Sequence[base.MetricaDiaria]) -> list[base.ObjetoAnuncioDados]:
    """Campanhas, conjuntos e anúncios citados nas métricas (inclui os já apagados)."""
    vistos: dict[str, base.ObjetoAnuncioDados] = {}
    for m in metricas:
        trio = [
            (base.TipoObjeto.CAMPANHA, m.campanha_externo_id, None, "campanha"),
            (base.TipoObjeto.CONJUNTO, m.conjunto_externo_id, m.campanha_externo_id, "conjunto"),
            (base.TipoObjeto.ANUNCIO, m.anuncio_externo_id, m.conjunto_externo_id, "anuncio"),
        ]
        for tipo, externo, pai, chave in trio:
            if externo and externo not in vistos:
                vistos[externo] = base.ObjetoAnuncioDados(
                    tipo=tipo,
                    externo_id=externo,
                    pai_externo_id=pai,
                    nome=m.nomes.get(chave) or "(sem nome)",
                    status="removido",
                )
    return list(vistos.values())


async def gravar_metricas(
    session: AsyncSession, conta: ContaAnuncio, metricas: Sequence[base.MetricaDiaria]
) -> int:
    """Upsert por anúncio e dia. Anúncios que já não existem na estrutura (apagados)
    são registrados com status `removido`, para o histórico não perder gasto."""
    if not metricas:
        return 0
    mapa = await mapa_objetos(session, conta)
    if any(m.anuncio_externo_id not in mapa for m in metricas):
        mapa = await gravar_objetos(
            session, conta, _objetos_das_metricas(metricas), sobrescrever=False
        )
    linhas = [
        {
            "objeto_id": mapa[m.anuncio_externo_id],
            "data": m.data,
            "organizacao_id": conta.organizacao_id,
            "gasto": m.gasto,
            "impressoes": m.impressoes,
            "alcance": m.alcance,
            "cliques": m.cliques,
            "cliques_link": m.cliques_link,
            "conversoes": m.conversoes,
            "receita": m.receita,
            "acoes": m.acoes,
        }
        for m in metricas
    ]
    # Uma linha por anúncio e dia: se a plataforma repetir, vale a última.
    linhas = list({(r["objeto_id"], r["data"]): r for r in linhas}.values())
    for lote in _lotes(linhas):
        stmt = insert(MetricaDiaria).values(list(lote))
        campos = [k for k in lote[0] if k not in ("objeto_id", "data", "organizacao_id")]
        stmt = stmt.on_conflict_do_update(
            index_elements=["objeto_id", "data"],
            set_={**{k: stmt.excluded[k] for k in campos}, "atualizado_em": func.now()},
        )
        await session.execute(stmt)
    return len(linhas)


async def gravar_sinais(
    session: AsyncSession, conta: ContaAnuncio, sinais: Sequence[base.SinalRastreamento]
) -> int:
    linhas = [
        {
            "conta_id": conta.id,
            "data": s.data,
            "pixel_id": s.pixel_id,
            "evento": s.evento[:100],
            "origem": s.origem[:32],
            "organizacao_id": conta.organizacao_id,
            "quantidade": s.quantidade,
            "qualidade_correspondencia": s.qualidade_correspondencia,
        }
        for s in sinais
    ]
    for lote in _lotes(linhas):
        stmt = insert(SinalRastreamento).values(list(lote))
        stmt = stmt.on_conflict_do_update(
            index_elements=["conta_id", "data", "pixel_id", "evento", "origem"],
            set_={
                "quantidade": stmt.excluded.quantidade,
                "qualidade_correspondencia": stmt.excluded.qualidade_correspondencia,
                "atualizado_em": func.now(),
            },
        )
        await session.execute(stmt)
    return len(linhas)


async def gravar_alteracoes(
    session: AsyncSession, conta: ContaAnuncio, alteracoes: Sequence[base.AlteracaoConta]
) -> int:
    """Grava o histórico de atividades. Uma atividade nunca muda: repetidas são ignoradas.
    Devolve quantas eram novas."""
    novas = 0
    linhas = [
        {
            "id": uuid.uuid4(),
            "organizacao_id": conta.organizacao_id,
            "conta_id": conta.id,
            "externo_id": a.externo_id,
            "autor": (a.autor or None) and a.autor[:200],
            "tipo": a.tipo[:100],
            "detalhe": a.detalhe,
            "ocorrida_em": a.ocorrida_em,
        }
        for a in alteracoes
    ]
    for lote in _lotes(linhas):
        stmt = (
            insert(AlteracaoConta)
            .values(list(lote))
            .on_conflict_do_nothing(constraint="uq_alteracoes_conta_conta_id_externo_id")
            .returning(AlteracaoConta.id)
        )
        novas += len((await session.execute(stmt)).all())
    return novas


async def gravar_quebras(
    session: AsyncSession, conta: ContaAnuncio, quebras: Sequence[base.MetricaSegmentada]
) -> int:
    """Substitui a fotografia das quebras da conta pela nova."""
    await session.execute(
        delete(MetricaSegmentada).where(
            MetricaSegmentada.organizacao_id == conta.organizacao_id,
            MetricaSegmentada.conta_id == conta.id,
        )
    )
    unicas: dict[tuple[str, str, str], dict[str, Any]] = {}
    for q in quebras:
        chave = (q.campanha_externo_id, q.dimensao, q.valor[:200])
        atual = unicas.get(chave)
        if atual is not None:  # a mesma faixa repetida (ex.: região sem nome): soma
            atual["gasto"] += q.gasto
            atual["impressoes"] += q.impressoes
            atual["cliques_link"] += q.cliques_link
            if q.resultados is not None:
                atual["resultados"] = (atual["resultados"] or 0) + q.resultados
            continue
        unicas[chave] = {
            "conta_id": conta.id, "organizacao_id": conta.organizacao_id,
            "campanha_externo_id": q.campanha_externo_id, "dimensao": q.dimensao,
            "valor": q.valor[:200], "inicio": q.inicio, "fim": q.fim, "gasto": q.gasto,
            "impressoes": q.impressoes, "cliques_link": q.cliques_link,
            "resultados": q.resultados, "indicador": (q.indicador or None) and q.indicador[:200],
        }  # fmt: skip
    for lote in _lotes(list(unicas.values())):
        await session.execute(insert(MetricaSegmentada).values(list(lote)))
    return len(unicas)


async def gravar_relevancia(
    session: AsyncSession, conta: ContaAnuncio, notas: Sequence[base.RelevanciaAnuncio]
) -> int:
    """Guarda as notas de relevância mais recentes em `detalhes["relevancia"]` do anúncio."""
    mapa = await mapa_objetos(session, conta)
    gravadas = 0
    for n in notas:
        objeto_id = mapa.get(n.anuncio_externo_id)
        if objeto_id is None:
            continue
        objeto = await session.get(ObjetoAnuncio, objeto_id)
        if objeto is None:
            continue
        objeto.detalhes = {**(objeto.detalhes or {}), "relevancia": {
            "qualidade": n.qualidade, "engajamento": n.engajamento, "conversao": n.conversao,
            "impressoes": n.impressoes, "inicio": n.inicio.isoformat(), "fim": n.fim.isoformat(),
        }}  # fmt: skip
        gravadas += 1
    return gravadas
