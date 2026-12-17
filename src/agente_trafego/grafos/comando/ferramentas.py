"""Ferramentas de leitura do Grafo de Comando (etapa 5: nada aqui escreve na Meta).

Cada função monta um bloco `Dados`: texto com os números já calculados pelo motor (cada
número com o seu marcador, ver `numeros.py`), as etiquetas para buscar itens da base de
conhecimento e o que mais o LLM precisa para redigir. Nenhum número é calculado pelo LLM.

Período: sempre dias completos terminando ontem (o dia de hoje ainda está acontecendo e
a coleta é diária). O bloco diz até que dia os dados chegam, para o gestor saber se a
coleta está em dia.
"""

import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.contas import regras_vigentes
from agente_trafego.db.leitura_decisao import montar_dados
from agente_trafego.db.models import ContaAnuncio
from agente_trafego.decisao import causa as causa_mod
from agente_trafego.decisao import estrutura, rastreamento
from agente_trafego.decisao.acoes import planejar_acoes
from agente_trafego.decisao.classificacao import Estado, classificar_conta
from agente_trafego.decisao.espelho import (
    RESULTADO_POR_OTIMIZACAO,
    LinhaEspelho,
    espelho,
    totais_por_resultado,
)
from agente_trafego.decisao.metricas import Totais, agregar, janela
from agente_trafego.decisao.regras import RegrasConta
from agente_trafego.decisao.tipos import DadosConta, Tipo
from agente_trafego.grafos.comando.numeros import Numeros

ZERO = Decimal(0)
MAX_CAMPANHAS = 5
MAX_CONTAS_VISAO = 15
ROTULO_TIPO = {Tipo.CAMPANHA: "campanha", Tipo.CONJUNTO: "conjunto", Tipo.ANUNCIO: "anúncio"}


@dataclass
class Dados:
    texto: str
    numeros: Numeros
    etiquetas: set[str] = field(default_factory=set)
    sem_metas: bool = False


def nome_resultado(evento: str | None) -> str:
    """'onsite_conversion.messaging_conversation_started_7d' vira 'conversas iniciadas'."""
    for acao, nome in RESULTADO_POR_OTIMIZACAO.values():
        if evento == acao:
            return nome
    return evento or "não definido"


def _data(d: date) -> str:
    return f"{d:%d/%m}"


def _ultimo_dia(dados: DadosConta) -> date | None:
    return max((d.data for d in dados.dias), default=None)


def _linha_metricas(n: Numeros, x: LinhaEspelho) -> str:
    partes = [f"gasto {n.reais(x.gasto)}"]
    if x.resultado == "vários":
        partes.append("resultados de tipos diferentes (veja por conjunto)")
    elif x.resultado and x.resultados is not None:
        partes.append(f"{n.inteiro(x.resultados)} {x.resultado}")
        if x.custo_por_resultado is not None:
            partes.append(f"custo por resultado {n.reais(x.custo_por_resultado)}")
    if x.ctr is not None:
        partes.append(f"CTR {n.pct(x.ctr, casas=2)}")
    if x.cpm is not None:
        partes.append(f"CPM {n.reais(x.cpm)}")
    return ", ".join(partes)


def _status(o) -> str:
    return "ativo" if o.ativo else ("arquivado" if o.arquivado else "pausado")


def _resumo_conta(n: Numeros, linhas: list[LinhaEspelho]) -> list[str]:
    topo = [x for x in linhas if x.nivel == 0]
    gasto = sum((x.gasto for x in topo), start=ZERO)
    out = [f"- valor usado: {n.reais(gasto)}"]
    for nome, (qtd, gasto_res) in totais_por_resultado(linhas).items():
        custo = f", custo por resultado {n.reais(gasto_res / qtd)}" if qtd else ""
        out.append(f"- {nome}: {n.inteiro(qtd)}{custo}")
    return out


def _comparacao(n: Numeros, atual: list[LinhaEspelho], anterior: list[LinhaEspelho]) -> list[str]:
    """Variação do gasto e do custo por resultado contra o período anterior de mesmo tamanho."""
    g1 = sum((x.gasto for x in atual if x.nivel == 0), start=ZERO)
    g0 = sum((x.gasto for x in anterior if x.nivel == 0), start=ZERO)
    out = []
    if g0:
        out.append(f"- gasto contra o período anterior: {n.reais(g0)} → {n.reais(g1)} "
                   f"({n.pct(g1 / g0 - 1, sinal=True)})")  # fmt: skip
    t0, t1 = totais_por_resultado(anterior), totais_por_resultado(atual)
    for nome in sorted(t1.keys() & t0.keys()):
        (q0, gr0), (q1, gr1) = t0[nome], t1[nome]
        if q0 and q1:
            c0, c1 = gr0 / q0, gr1 / q1
            out.append(f"- {nome} antes: {n.inteiro(q0)} a {n.reais(c0)}; agora: {n.inteiro(q1)} "
                       f"a {n.reais(c1)} (custo {n.pct(c1 / c0 - 1, sinal=True)})")  # fmt: skip
    return out


async def _carregar(session: AsyncSession, conta: ContaAnuncio, agora: datetime):
    regras = await regras_vigentes(session, organizacao_id=conta.organizacao_id, conta_id=conta.id)
    dados, inferido = await montar_dados(
        session, conta, evento_conversao=regras.evento_conversao if regras else None, agora=agora
    )
    # Coleta atrasada: os períodos terminam no último dia coletado, para nunca comparar uma
    # semana incompleta com uma semana cheia (isso fabricava "quedas" que não existiam).
    ultimo = _ultimo_dia(dados)
    if ultimo is not None and ultimo < dados.hoje - timedelta(days=1):
        dados = replace(dados, hoje=ultimo + timedelta(days=1))
    return dados, regras, inferido


def _cabecalho(conta: ContaAnuncio, dados: DadosConta, inicio: date, fim: date) -> list[str]:
    ultimo = _ultimo_dia(dados)
    linhas = [f"CONTA: {conta.nome} (status na Meta: {conta.status or 'desconhecido'})",
              f"PERÍODO: {_data(inicio)} a {_data(fim)} (dias completos, até ontem)"]  # fmt: skip
    if ultimo is None:
        linhas.append("ATENÇÃO: não há métricas coletadas desta conta.")
    elif ultimo < fim:
        linhas.append(f"ATENÇÃO: a última coleta trouxe dados só até {_data(ultimo)}.")
    if ultimo is not None and ultimo == fim:
        linhas.append(f"(dados coletados até {_data(ultimo)}; o período termina nesse dia)")
    return linhas


async def visao_geral(
    session: AsyncSession, contas: list[ContaAnuncio], agora: datetime, dias: int = 7
) -> Dados:
    n = Numeros()
    blocos: list[str] = []
    com_gasto = 0
    for conta in contas[:MAX_CONTAS_VISAO]:
        dados, _, _ = await _carregar(session, conta, agora)
        inicio, fim = janela(dados.hoje, dias)
        atual = espelho(dados, inicio, fim)
        anterior = espelho(dados, *janela(dados.hoje, dias, deslocamento=dias))
        blocos.append(f"\n## {conta.nome} (status na Meta: {conta.status or 'desconhecido'})")
        if not any(x.gasto for x in atual):
            blocos.append("- sem gasto no período")
            continue
        com_gasto += 1
        blocos += _resumo_conta(n, atual) + _comparacao(n, atual, anterior)
    linhas = [(f"CARTEIRA: {n.inteiro(len(contas))} conta(s), {n.inteiro(com_gasto)} com gasto "
              f"nos últimos {n.inteiro(dias)} dias até ontem. Por conta:"), *blocos]  # fmt: skip
    if len(contas) > MAX_CONTAS_VISAO:
        linhas.append(f"\n(mais {len(contas) - MAX_CONTAS_VISAO} contas não listadas)")
    return Dados("\n".join(linhas), n, {"diagnostico"})


async def consultar(
    session: AsyncSession,
    conta: ContaAnuncio,
    agora: datetime,
    *,
    objeto_id: str | None = None,
    dias: int = 7,
) -> Dados:
    n = Numeros()
    dados, _, _ = await _carregar(session, conta, agora)
    inicio, fim = janela(dados.hoje, dias)
    atual = espelho(dados, inicio, fim)
    anterior = espelho(dados, *janela(dados.hoje, dias, deslocamento=dias))
    linhas = _cabecalho(conta, dados, inicio, fim)
    if objeto_id:
        alvo = next((x for x in atual if x.objeto.id == objeto_id), None)
        o = dados.objeto(objeto_id)
        if o is None:
            linhas.append("O objeto pedido não está nesta conta.")
        elif alvo is None:
            linhas.append(f"{ROTULO_TIPO[o.tipo]} {o.nome} ({_status(o)}): sem gasto no período.")
        else:
            linhas.append(f"\n{ROTULO_TIPO[o.tipo].upper()}: {o.nome} ({_status(o)})")
            linhas.append(f"- {_linha_metricas(n, alvo)}")
            antes = next((x for x in anterior if x.objeto.id == objeto_id), None)
            if antes and antes.custo_por_resultado and alvo.custo_por_resultado:
                linhas.append(f"- custo por resultado no período anterior: "
                              f"{n.reais(antes.custo_por_resultado)} ("
                              f"{n.pct(alvo.custo_por_resultado / antes.custo_por_resultado - 1, sinal=True)})")  # fmt: skip
            filhos = [x for x in atual if x.objeto.pai_id == objeto_id][:MAX_CAMPANHAS]
            for x in filhos:
                linhas.append(f"  - {ROTULO_TIPO[x.objeto.tipo]} {x.objeto.nome} "
                              f"({_status(x.objeto)}): {_linha_metricas(n, x)}")  # fmt: skip
        return Dados("\n".join(linhas), n, {"diagnostico"})

    linhas.append("\nTOTAL DA CONTA")
    linhas += _resumo_conta(n, atual) + _comparacao(n, atual, anterior)
    campanhas = [x for x in atual if x.nivel == 0][:MAX_CAMPANHAS]
    if campanhas:
        linhas.append("\nCAMPANHAS (maiores gastos)")
    for x in campanhas:
        linhas.append(f"- {x.objeto.nome} ({_status(x.objeto)}): {_linha_metricas(n, x)}")
    return Dados("\n".join(linhas), n, {"diagnostico"})


def _bloco_analise(n: Numeros, dados: DadosConta, regras: RegrasConta, inferido: bool) -> list[str]:
    linhas = [f"\nMETAS QUE O GESTOR DEFINIU: custo por resultado alvo {n.reais(regras.alvo_cpa)}"
              if regras.alvo_cpa else "\nMETAS QUE O GESTOR DEFINIU: por ROAS"]  # fmt: skip
    linhas.append(f"- resultado considerado: {nome_resultado(dados.evento_conversao)}"
                  + (" (o gestor não definiu; é o mais frequente em 30 dias)" if inferido else ""))  # fmt: skip
    classes = classificar_conta(dados, regras)
    por_anuncio = agregar(dados.dias, *janela(dados.hoje, 7), Tipo.ANUNCIO)
    linhas.append("\nCLASSIFICAÇÃO DOS ANÚNCIOS (últimos 7 dias)")
    for estado in (Estado.VENCEDOR, Estado.CANSANDO, Estado.PERDEDOR, Estado.PROMISSOR):
        itens = sorted((c for c in classes.values() if c.estado == estado),
                       key=lambda c: -por_anuncio.get(c.anuncio_id, Totais()).gasto)[:3]  # fmt: skip
        for c in itens:
            o = dados.objeto(c.anuncio_id)
            t = por_anuncio.get(c.anuncio_id, Totais())
            extra = ""
            if "p_bate_alvo" in c.justificativa:
                extra = f", chance de bater o alvo {n.pct(c.justificativa['p_bate_alvo'])}"
            if c.justificativa.get("cpa_3d_sobre_historico"):
                extra += (f", custo dos últimos 3 dias "
                          f"{n.decimal(c.justificativa['cpa_3d_sobre_historico'], 1)}x o histórico")  # fmt: skip
            cpa = f", custo por resultado {n.reais(t.cpa)}" if t.cpa is not None else ""
            linhas.append(f"- [{estado.value}] {o.nome if o else c.anuncio_id}: "
                          f"gasto {n.reais(t.gasto)}{cpa}{extra}")  # fmt: skip
    plano = planejar_acoes(dados, classes, regras)
    linhas.append("\nO QUE O MOTOR FARIA (nada é executado nesta fase)")
    for ac in plano.acoes[:6]:
        o = dados.objeto(ac.objeto_id)
        valor = (f": {n.reais(ac.valor_atual)} → {n.reais(ac.valor_novo)}"
                 if ac.valor_novo is not None and ac.valor_atual is not None else "")  # fmt: skip
        linhas.append(f"- {ac.tipo.value} em {o.nome if o else ac.objeto_id}{valor} ({ac.motivo})")
    if not plano.acoes:
        linhas.append("- nenhuma ação: nada passou dos critérios")
    for ac, erros in plano.bloqueadas[:4]:
        o = dados.objeto(ac.objeto_id)
        linhas.append(f"- barrada: {ac.tipo.value} em {o.nome if o else ac.objeto_id} "
                      f"({'; '.join(erros)})")  # fmt: skip
    achados = list(rastreamento.checar(dados) or []) + list(
        estrutura.checar(dados, regras.alvo_cpa) or []
    )
    if achados:
        linhas.append("\nCHECAGENS DE RASTREAMENTO E ESTRUTURA")
        for a in achados[:5]:
            linhas.append(f"- [{a.gravidade.value}] {a.titulo}")
    return linhas


POUCO_VOLUME = 10  # abaixo disso a diferença de custo pode ser acaso


def _comparacao_sem_meta(n: Numeros, linhas: list[LinhaEspelho]) -> list[str]:
    """Sem meta, compara os anúncios pelo custo por resultado contra a média da conta,
    separado por tipo de resultado. Não classifica: mostra quem está melhor e pior."""
    anuncios = [x for x in linhas if x.nivel == 2 and x.gasto > 0 and x.resultado
                and x.resultado != "vários"]  # fmt: skip
    if not anuncios:
        return []
    out = ["\nCOMPARAÇÃO ENTRE ANÚNCIOS (custo por resultado contra a média da conta)"]
    for nome, (qtd, gasto) in totais_por_resultado(linhas).items():
        grupo = [x for x in anuncios if x.resultado == nome]
        if not grupo or not qtd:
            continue
        media = gasto / qtd
        out.append(f"{nome}: média da conta {n.reais(media)}")
        com = sorted((x for x in grupo if x.resultados), key=lambda x: x.custo_por_resultado)
        sem = sorted((x for x in grupo if not x.resultados), key=lambda x: x.gasto, reverse=True)
        for x in com[:5]:
            aviso = " (pouco volume, pode ser acaso)" if x.resultados < POUCO_VOLUME else ""
            out.append(f"- {x.objeto.nome}: {_linha_metricas(n, x)}{aviso}")
        if len(com) > 5:
            pior = com[-1]
            out.append(f"- pior custo: {pior.objeto.nome}: {_linha_metricas(n, pior)}")
        for x in sem[:2]:
            out.append(f"- {x.objeto.nome}: gasto {n.reais(x.gasto)} sem nenhum resultado")
    return out


async def analisar(session: AsyncSession, conta: ContaAnuncio, agora: datetime) -> Dados:
    n = Numeros()
    dados, regras, inferido = await _carregar(session, conta, agora)
    inicio, fim = janela(dados.hoje, 7)
    linhas = _cabecalho(conta, dados, inicio, fim)
    atual = espelho(dados, inicio, fim)
    linhas.append("\nTOTAL DA CONTA")
    linhas += _resumo_conta(n, atual)
    if regras is None:
        linhas += _comparacao_sem_meta(n, atual)
        linhas.append("\nSEM METAS: o gestor ainda não definiu o custo por resultado bom para "
                      "esta conta. Responda com a COMPARAÇÃO acima (melhor e pior custo contra a "
                      "média da conta), sem chamar de vencedor ou perdedor; no fim, ofereça "
                      "definir a meta para a análise ficar mais precisa.")  # fmt: skip
        return Dados("\n".join(linhas), n, {"diagnostico", "estrutura"}, sem_metas=True)
    linhas += _bloco_analise(n, dados, regras, inferido)
    return Dados("\n".join(linhas), n, {"diagnostico", "estrutura", "rastreamento"})


async def causa(
    session: AsyncSession, conta: ContaAnuncio, agora: datetime, dias: int = 7
) -> Dados:
    n = Numeros()
    dados, _, inferido = await _carregar(session, conta, agora)
    d = causa_mod.decompor(dados, dias)
    linhas = _cabecalho(conta, dados, *d.periodo_atual)
    linhas.append(f"COMPARADO COM: {_data(d.periodo_anterior[0])} a {_data(d.periodo_anterior[1])}")
    linhas.append(f"RESULTADO CONSIDERADO: {nome_resultado(dados.evento_conversao)}"
                  + (" (o mais frequente em 30 dias)" if inferido else ""))  # fmt: skip
    if d.cpa_antes is not None and d.cpa_depois is not None:
        linhas.append(f"\nCUSTO POR RESULTADO: {n.reais(d.cpa_antes)} → {n.reais(d.cpa_depois)} "
                      f"({n.pct(d.variacao_cpa, sinal=True)})")  # fmt: skip
    else:
        linhas.append("\nCUSTO POR RESULTADO: sem resultados em um dos períodos")
    linhas.append("DECOMPOSIÇÃO (custo = CPM ÷ (CTR × conversão depois do clique)), do que mais "
                  "pesou para o que menos pesou:")  # fmt: skip
    for f in d.fatores:
        efeito = "encareceu" if f.contribuicao > 0 else "barateou"
        if f.nome == "cpm":
            antes, depois = n.reais(f.antes), n.reais(f.depois)
        else:
            antes, depois = n.pct(f.antes, casas=2), n.pct(f.depois, casas=2)
        variacao = n.pct(f.depois / f.antes - 1, sinal=True) if f.antes else "-"
        linhas.append(f"- {f.rotulo}: {antes} → {depois} ({variacao}); {efeito} o resultado; "
                      f"peso {n.pct(f.peso)} da variação")  # fmt: skip
    linhas.append("ACASO: " + ("a variação cabe no acaso; trate os fatores como pista e espere "
                               "mais dados antes de mexer" if d.dentro_do_ruido else
                               "a variação é maior do que o acaso explicaria"))  # fmt: skip
    if d.mix and d.mix.get("principais"):
        linhas.append("MUDANÇA DE VERBA ENTRE CAMPANHAS (fatia do gasto antes → agora):")
        for e in d.mix["principais"][:3]:
            linhas.append(f"- {e['nome']}: {n.pct(e['fatia_antes'])} → {n.pct(e['fatia_depois'])}")
    ev = d.eventos
    linhas.append(f"NO PERÍODO: {n.inteiro(ev['alteracoes'])} alterações na conta, "
                  f"{n.inteiro(ev['anuncios_novos'])} anúncios novos, eventos do pixel "
                  f"{n.inteiro(ev['eventos_pixel_antes'])} → {n.inteiro(ev['eventos_pixel_depois'])}")  # fmt: skip
    if ev.get("alteracoes_por_app"):
        apps = ", ".join(f"{k} ({n.inteiro(v)})" for k, v in ev["alteracoes_por_app"].items())
        linhas.append(f"- alterações por app: {apps}")
    for obs in d.observacoes:
        if "p =" not in obs:  # o p-valor já está dito como "cabe no acaso"
            linhas.append(f"- observação: {obs}")
    return Dados("\n".join(linhas), n, {"causa"})


def periodo_padrao(dias: int | None) -> int:
    return max(1, min(dias or 7, 90))


def data_limite(texto: str | None, hoje: date) -> date | None:
    """'20/12/2026' ou '20/12' (ano corrente, ou o próximo se a data já passou)."""
    if not texto:
        return None
    partes = texto.strip().split("/")
    try:
        dia, mes = int(partes[0]), int(partes[1])
        ano = int(partes[2]) if len(partes) > 2 else hoje.year
        if ano < 100:
            ano += 2000
        d = date(ano, mes, dia)
    except (ValueError, IndexError):
        return None
    if len(partes) == 2 and d < hoje:
        d = d.replace(year=d.year + 1)
    return d


def ontem(agora: datetime) -> date:
    return (agora - timedelta(days=1)).date()


_MARCADOR_COM_VALOR = re.compile(r"\{n\d+\} \(= ([^)]*)\)")


def texto_plano(dados: Dados) -> str:
    """O texto das ferramentas sem os marcadores: `{n3} (= R$ 10,00)` vira `R$ 10,00`.

    O modo copiloto escreve os números como vieram; a conferência é feita depois,
    comparando cada número da resposta com o que as consultas devolveram."""
    return _MARCADOR_COM_VALOR.sub(r"\1", dados.texto)
