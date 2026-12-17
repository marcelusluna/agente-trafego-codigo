"""Monta a entrada do motor de decisão (`DadosConta`) a partir do banco.

O motor é puro; esta é a ponte. Aqui ficam as interpretações dos dados da coleta:
- qual ação conta como conversão (regras da conta ou a mais frequente em 30 dias);
- status efetivo (só `active` está ativo; `archived`, `deleted` e `removido` são
  arquivados);
- orçamento de 24 horas atrás e último ajuste, pelo histórico de alterações;
- restrições do gestor: proteções válidas e discordâncias dos últimos 7 dias
  (seção 10.4), que o motor respeita;
- fase de aprendizado: a da Meta quando vem; senão, estimada pela regra prática da Meta
  (criação ou mudança significativa nos últimos 7 dias e menos de 50 conversões desde
  então). A estimativa é conservadora: na dúvida, trava ajustes de orçamento.
"""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.memoria import fatos_vigentes, opinioes_desde
from agente_trafego.db.models import (
    AlteracaoConta,
    ContaAnuncio,
    MetricaDiaria,
    ObjetoAnuncio,
    SinalRastreamento,
    StatusConta,
    TipoObjetoAnuncio,
)
from agente_trafego.decisao.tipos import (
    Alteracao,
    DadosConta,
    EstadoConta,
    LinhaDia,
    Objeto,
    SinalDia,
    Tipo,
)
from agente_trafego.fuso import fuso_da_conta
from agente_trafego.integracoes.meta.conversores import CONVERSAO_PRINCIPAL, de_centavos
from agente_trafego.memoria.aprendizado import DIAS_SILENCIO, restricoes_vigentes

VISITA_PERFIL = "profile_visit_view"

DIAS_CARREGADOS = 45
EVENTOS_ORCAMENTO = {"update_campaign_budget", "update_ad_set_budget"}
MUDANCAS_QUE_REINICIAM_APRENDIZADO = {
    "create_ad_set", "update_ad_set_target_spec", "update_ad_set_optimization_goal",
    "update_ad_set_bid_strategy", "update_ad_set_bid_amount", "create_ad",
    "update_ad_set_budget", "update_campaign_budget",
}  # fmt: skip
CONVERSOES_PARA_SAIR_DO_APRENDIZADO = 50
ARQUIVADOS = {"archived", "deleted", "removido"}
CANDIDATAS = [t for grupo in CONVERSAO_PRINCIPAL for t in grupo]


def _dec(v) -> Decimal:
    return Decimal(str(v)) if v not in (None, "") else Decimal(0)


def evento_mais_frequente(linhas: list[MetricaDiaria]) -> str | None:
    """Ação de conversão com mais ocorrências no período (empate: a de maior prioridade)."""
    totais: dict[str, Decimal] = defaultdict(Decimal)
    for m in linhas:
        for tipo, valor in (m.acoes or {}).get("acoes", {}).items():
            if tipo in CANDIDATAS:
                totais[tipo] += _dec(valor)
    if not totais:
        return None
    return max(totais, key=lambda t: (totais[t], -CANDIDATAS.index(t)))


def _valor_orcamento(dados: dict, lado: str, moeda: str) -> Decimal | None:
    """Valor antes ou depois de uma alteração de orçamento (vem em centavos)."""
    bloco = (dados or {}).get(lado)
    if isinstance(bloco, dict):
        return de_centavos(bloco.get(lado), moeda)
    return de_centavos(bloco, moeda) if bloco is not None else None


async def montar_dados(
    session: AsyncSession,
    conta: ContaAnuncio,
    *,
    evento_conversao: str | None = None,
    agora: datetime | None = None,
) -> tuple[DadosConta, bool]:
    """Devolve (dados para o motor, se o evento de conversão foi inferido)."""
    agora = agora or datetime.now(UTC)
    hoje = agora.astimezone(fuso_da_conta(conta)).date()
    desde = hoje - timedelta(days=DIAS_CARREGADOS)
    filtro = (ObjetoAnuncio.organizacao_id == conta.organizacao_id) & (
        ObjetoAnuncio.conta_id == conta.id
    )
    objetos = list(await session.scalars(select(ObjetoAnuncio).where(filtro)))
    por_uuid = {o.id: o for o in objetos}
    metricas = list(
        await session.scalars(
            select(MetricaDiaria)
            .join(ObjetoAnuncio, ObjetoAnuncio.id == MetricaDiaria.objeto_id)
            .where(filtro, MetricaDiaria.data >= desde)
            .order_by(MetricaDiaria.data)
        )
    )
    alteracoes = list(
        await session.scalars(
            select(AlteracaoConta).where(
                AlteracaoConta.organizacao_id == conta.organizacao_id,
                AlteracaoConta.conta_id == conta.id,
                AlteracaoConta.ocorrida_em >= datetime.combine(desde, datetime.min.time(), UTC),
            )
        )
    )
    sinais = list(
        await session.scalars(
            select(SinalRastreamento).where(
                SinalRastreamento.organizacao_id == conta.organizacao_id,
                SinalRastreamento.conta_id == conta.id,
                SinalRastreamento.data >= desde,
            )
        )
    )
    inicio_mes = hoje.replace(day=1)
    gasto_mes = await session.scalar(
        select(func.coalesce(func.sum(MetricaDiaria.gasto), 0))
        .join(ObjetoAnuncio, ObjetoAnuncio.id == MetricaDiaria.objeto_id)
        .where(filtro, MetricaDiaria.data >= inicio_mes, MetricaDiaria.data < hoje)
    )

    inferido = evento_conversao is None
    if inferido:
        recentes = [m for m in metricas if m.data >= hoje - timedelta(days=30)]
        evento_conversao = evento_mais_frequente(recentes)

    externo = {o.id: o.externo_id for o in objetos}

    def pai(o: ObjetoAnuncio) -> ObjetoAnuncio | None:
        return por_uuid.get(o.pai_id) if o.pai_id else None

    linhas = []
    conv_por_conjunto_desde: dict[str, list[tuple[date, Decimal]]] = defaultdict(list)
    for m in metricas:
        anuncio = por_uuid[m.objeto_id]
        conjunto = pai(anuncio)
        campanha = pai(conjunto) if conjunto else None
        acoes = {k: _dec(v) for k, v in (m.acoes or {}).get("acoes", {}).items()}
        res = (m.acoes or {}).get("resultado") or {}
        if res.get("indicador") == VISITA_PERFIL and VISITA_PERFIL not in acoes:
            acoes[VISITA_PERFIL] = _dec(res.get("valor"))  # só vem como resultado da campanha
        valores = (m.acoes or {}).get("valores", {})
        conversoes = acoes.get(evento_conversao, Decimal(0)) if evento_conversao else Decimal(0)
        receita = _dec(valores.get(evento_conversao)) if evento_conversao in valores else Decimal(0)
        linha = LinhaDia(
            anuncio_id=anuncio.externo_id,
            conjunto_id=conjunto.externo_id if conjunto else "",
            campanha_id=campanha.externo_id if campanha else "",
            data=m.data,
            gasto=m.gasto,
            impressoes=m.impressoes,
            alcance=m.alcance,
            cliques=m.cliques,
            cliques_link=m.cliques_link,
            conversoes=conversoes,
            receita=receita,
            acoes=acoes,
        )
        linhas.append(linha)
        conv_por_conjunto_desde[linha.conjunto_id].append((m.data, conversoes))

    # Alterações: orçamento de 24h atrás, último ajuste e mudanças que reiniciam aprendizado.
    alts = []
    orcamento_24h: dict[str, Decimal] = {}
    ultimo_ajuste: dict[str, datetime] = {}
    ultima_mudanca: dict[str, datetime] = {}
    for a in sorted(alteracoes, key=lambda a: a.ocorrida_em):
        oid = a.detalhe.get("objeto_id")
        alts.append(Alteracao(oid, a.tipo, a.ocorrida_em, a.autor, a.detalhe.get("app_nome")))
        if not oid:
            continue
        if a.tipo in EVENTOS_ORCAMENTO:
            ultimo_ajuste[oid] = a.ocorrida_em
            if a.ocorrida_em >= agora - timedelta(hours=24) and oid not in orcamento_24h:
                antes = _valor_orcamento(a.detalhe.get("dados"), "old_value", conta.moeda)
                if antes is not None:
                    orcamento_24h[oid] = antes
        if a.tipo in MUDANCAS_QUE_REINICIAM_APRENDIZADO:
            ultima_mudanca[oid] = a.ocorrida_em

    def aprendizado_conjunto(o: ObjetoAnuncio) -> bool:
        fase = (o.detalhes or {}).get("fase_aprendizado")
        if fase:
            return fase == "LEARNING"
        mudanca = ultima_mudanca.get(o.externo_id)
        if mudanca is None or mudanca < agora - timedelta(days=7):
            return False
        desde_mudanca = sum(
            c for d, c in conv_por_conjunto_desde.get(o.externo_id, []) if d >= mudanca.date()
        )
        return desde_mudanca < CONVERSOES_PARA_SAIR_DO_APRENDIZADO

    aprendendo = {
        o.externo_id
        for o in objetos
        if o.tipo == TipoObjetoAnuncio.CONJUNTO and o.status == "active" and aprendizado_conjunto(o)
    }
    campanhas_aprendendo = {
        externo[o.pai_id] for o in objetos if o.externo_id in aprendendo and o.pai_id
    }

    saida = []
    for o in objetos:
        d = o.detalhes or {}
        campanha = pai(o) if o.tipo == TipoObjetoAnuncio.CONJUNTO else None
        em_aprendizado = (
            o.externo_id in aprendendo
            or o.externo_id in campanhas_aprendendo
            or (o.tipo == TipoObjetoAnuncio.ANUNCIO and pai(o) and pai(o).externo_id in aprendendo)
        )
        saida.append(
            Objeto(
                id=o.externo_id,
                tipo=Tipo(o.tipo.value),
                nome=o.nome,
                pai_id=externo.get(o.pai_id) if o.pai_id else None,
                ativo=o.status == "active",
                arquivado=o.status in ARQUIVADOS,
                orcamento=o.orcamento,
                orcamento_24h_atras=orcamento_24h.get(o.externo_id),
                em_aprendizado=bool(em_aprendizado),
                ultimo_ajuste=ultimo_ajuste.get(o.externo_id),
                evento_otimizacao=d.get("evento_otimizacao"),
                evento_pixel_otimizado=(d.get("objeto_promovido") or {}).get("custom_event_type"),
                objetivo=d.get("objetivo") or ((campanha.detalhes or {}).get("objetivo") if campanha else None),
                publico=d.get("publico") or {},
                url_destino=d.get("url_destino"),
            )
        )  # fmt: skip

    proximo_mes = (inicio_mes + timedelta(days=32)).replace(day=1)
    dados = DadosConta(
        hoje=hoje,
        agora=agora,
        estado=EstadoConta(
            ativa=conta.status == StatusConta.ATIVA,
            problema_pagamento=conta.status == StatusConta.PAGAMENTO_PENDENTE,
            gasto_mes=Decimal(gasto_mes),
            dias_restantes_mes=(proximo_mes - hoje).days,
        ),
        objetos=tuple(sorted(saida, key=lambda o: o.id)),
        dias=tuple(linhas),
        alteracoes=tuple(alts),
        sinais=tuple(
            SinalDia(
                s.data, s.pixel_id, s.evento, s.origem, s.quantidade, s.qualidade_correspondencia
            )
            for s in sorted(sinais, key=lambda s: (s.data, s.pixel_id, s.evento, s.origem))
        ),
        evento_conversao=evento_conversao,
        restricoes=restricoes_vigentes(
            await fatos_vigentes(session, conta, agora),
            await opinioes_desde(session, conta, agora - timedelta(days=DIAS_SILENCIO)),
            agora,
        ),
    )
    return dados, inferido
