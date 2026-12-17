"""Coleta de uma conta de anúncio: lê a plataforma e grava no banco (seções 11.1 e 11.2).

Só conhece o contrato `PlataformaAnuncios`, então serve para Meta hoje e Google depois.
Na primeira coleta de uma conta, busca 90 dias de histórico (seção 11.1, item 8); a
coleta diária agendada (etapa 11) usa a mesma função com 7 ou 28 dias.

As métricas são buscadas em janelas de até 30 dias, para uma falha no meio não perder
tudo e para cada relatório da Meta ficar leve.
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db import anuncios as repo
from agente_trafego.db.models import ContaAnuncio
from agente_trafego.integracoes.base import PlataformaAnuncios

log = structlog.get_logger(__name__)

DIAS_HISTORICO_INICIAL = 90
DIAS_QUEBRAS = 30  # quebras por idade, posicionamento, região e horário
DIAS_RELEVANCIA = 7  # notas de relevância dos anúncios
JANELA_METRICAS_DIAS = 30


@dataclass
class ResumoColeta:
    inicio: date
    fim: date
    objetos: dict[str, int] = field(default_factory=dict)
    criativos: int = 0
    metricas: int = 0
    gasto: float = 0.0
    sinais: int = 0
    quebras: int = 0
    relevancia: int = 0
    alteracoes_novas: int = 0
    avisos: list[str] = field(default_factory=list)


def _janelas(inicio: date, fim: date, dias: int):
    atual = inicio
    while atual <= fim:
        ate = min(atual + timedelta(days=dias - 1), fim)
        yield atual, ate
        atual = ate + timedelta(days=1)


async def _gravar_saude(conta: ContaAnuncio, plataforma: PlataformaAnuncios) -> None:
    """Saldo, limite e motivo de desativação. Falha aqui não derruba a coleta."""
    ler = getattr(plataforma, "saude_conta", None)
    if ler is None:
        return
    try:
        conta.saude = await ler(conta.conta_externa_id)
    except Exception:
        log.warning("coleta.saude_falhou", conta=conta.conta_externa_id, exc_info=True)


async def _gravar_seguidores(
    conta: ContaAnuncio, plataforma: PlataformaAnuncios, hoje: date
) -> None:
    """Total de seguidores do perfil do Instagram da conta, um registro por dia; o do dia
    anterior fica em "anterior" para o relatório diário calcular os novos."""
    ler = getattr(plataforma, "seguidores", None)
    if ler is None:
        return
    try:
        lido = await ler(conta.conta_externa_id)
    except Exception:
        log.warning("coleta.seguidores_falhou", conta=conta.conta_externa_id, exc_info=True)
        return
    if not lido:
        return
    atual = dict(conta.seguidores or {})
    anterior = atual.get("anterior")
    if (
        atual.get("data")
        and atual["data"] != hoje.isoformat()
        and atual.get("perfil") == lido["perfil"]
    ):
        anterior = {"data": atual["data"], "total": atual["total"]}
    elif atual.get("perfil") != lido["perfil"]:
        anterior = None
    conta.seguidores = {**lido, "data": hoje.isoformat(), "anterior": anterior}


async def coletar_conta(
    session: AsyncSession,
    conta: ContaAnuncio,
    plataforma: PlataformaAnuncios,
    *,
    dias: int = DIAS_HISTORICO_INICIAL,
    hoje: date | None = None,
    quebras: bool = True,
) -> ResumoColeta:
    """Coleta estrutura, métricas, sinais de rastreamento e alterações da conta.

    Grava cada parte assim que chega (com flush); quem chama decide o commit. Rodar de
    novo é seguro: tudo é upsert.
    """
    hoje = hoje or date.today()
    fim = hoje - timedelta(days=1)  # só dias completos
    inicio = fim - timedelta(days=dias - 1)
    externo = conta.conta_externa_id
    resumo = ResumoColeta(inicio=inicio, fim=fim)

    estrutura = await plataforma.estrutura(externo)
    mapa = await repo.gravar_objetos(session, conta, estrutura.objetos)
    resumo.criativos = await repo.gravar_criativos(session, conta, estrutura.criativos, mapa)
    for o in estrutura.objetos:
        resumo.objetos[o.tipo.value] = resumo.objetos.get(o.tipo.value, 0) + 1
    await session.flush()
    log.info("coleta.estrutura", conta=externo, **resumo.objetos)

    for de, ate in _janelas(inicio, fim, JANELA_METRICAS_DIAS):
        metricas = await plataforma.metricas_diarias(externo, de, ate)
        resumo.metricas += await repo.gravar_metricas(session, conta, metricas)
        resumo.gasto += float(sum(m.gasto for m in metricas))
        await session.flush()
        log.info("coleta.metricas", conta=externo, de=str(de), ate=str(ate), linhas=len(metricas))

    if quebras:  # as consultas mais pesadas: a coleta diária só faz uma vez por semana
        inicio_quebras = fim - timedelta(days=DIAS_QUEBRAS - 1)
        dados = await plataforma.quebras(externo, inicio_quebras, fim)
        resumo.quebras = await repo.gravar_quebras(session, conta, dados)
        notas = await plataforma.relevancia_anuncios(
            externo, fim - timedelta(days=DIAS_RELEVANCIA - 1), fim
        )
        resumo.relevancia = await repo.gravar_relevancia(session, conta, notas)
        await session.flush()
        log.info("coleta.quebras", conta=externo, quebras=resumo.quebras,
                 relevancia=resumo.relevancia)  # fmt: skip

    sinais = await plataforma.sinais_rastreamento(externo, inicio, fim)
    resumo.sinais = await repo.gravar_sinais(session, conta, sinais)
    if not sinais:
        resumo.avisos.append("nenhum evento de pixel no período (ou pixel sem acesso)")

    desde = datetime.combine(inicio, time.min, UTC)
    ate_agora = datetime.now(UTC)
    alteracoes = await plataforma.historico_alteracoes(externo, desde, ate_agora)
    resumo.alteracoes_novas = await repo.gravar_alteracoes(session, conta, alteracoes)
    await _gravar_saude(conta, plataforma)
    await _gravar_seguidores(conta, plataforma, hoje)
    await session.flush()
    log.info("coleta.concluida", conta=externo, metricas=resumo.metricas)
    return resumo
