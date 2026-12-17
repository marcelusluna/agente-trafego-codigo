"""Contexto completo de uma conta para o copiloto (dados que já estão no banco).

Quatro leituras que um sênior faria antes de concluir qualquer coisa:
- funil da conversa no WhatsApp (iniciou, respondeu, aprofundou), por campanha e conjunto;
- histórico de alterações (quem mudou o quê e quando);
- entrega contra orçamento (a Meta gastou o que podia?);
- tendência semanal (esta semana é normal para a conta ou fora da curva?).

Todo número sai pronto daqui, com o período escrito. Cada comparação diz se há dado
suficiente: com amostra pequena, ou diferença que cabe no acaso, a saída avisa, para a
IA tratar como sinal e não como conclusão.
"""

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.models import (
    AlteracaoConta,
    ContaAnuncio,
    MetricaDiaria,
    MetricaSegmentada,
    ObjetoAnuncio,
)
from agente_trafego.decisao.espelho import NOME_EVENTO_PIXEL, RESULTADO_POR_OTIMIZACAO
from agente_trafego.decisao.metricas import janela
from agente_trafego.grafos.comando.numeros import inteiro, percentual, reais

INICIOU = "onsite_conversion.messaging_conversation_started_7d"
RESPONDEU = "onsite_conversion.messaging_first_reply"
DUAS = "onsite_conversion.messaging_user_depth_2_message_send"
TRES = "onsite_conversion.messaging_user_depth_3_message_send"
AMOSTRA_MINIMA = 30  # conversas para tratar uma taxa ou custo como conclusão


def _data(d: date) -> str:
    return f"{d:%d/%m}"


def _acao(acoes: dict[str, Any], chave: str) -> float:
    try:
        return float((acoes.get("acoes") or {}).get(chave) or 0)
    except (TypeError, ValueError):
        return 0.0


@dataclass
class Soma:
    gasto: float = 0.0
    impressoes: int = 0
    cliques_link: int = 0
    iniciou: float = 0.0
    respondeu: float = 0.0
    duas: float = 0.0
    tres: float = 0.0
    dias_com_gasto: set = field(default_factory=set)

    def add(self, m: MetricaDiaria) -> None:
        self.gasto += float(m.gasto)
        self.impressoes += m.impressoes
        self.cliques_link += m.cliques_link
        a = m.acoes or {}
        self.iniciou += _acao(a, INICIOU)
        self.respondeu += _acao(a, RESPONDEU)
        self.duas += _acao(a, DUAS)
        self.tres += _acao(a, TRES)
        if m.gasto:
            self.dias_com_gasto.add(m.data)


def _taxa(a: float, b: float) -> float | None:
    return a / b if b else None


def mesmo_patamar(x1: float, n1: float, x2: float, n2: float) -> bool:
    """Teste de duas proporções (95%): a diferença entre as taxas cabe no acaso?"""
    if min(n1, n2) <= 0:
        return True
    p1, p2 = x1 / n1, x2 / n2
    p = (x1 + x2) / (n1 + n2)
    erro = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    return erro == 0 or abs(p1 - p2) / erro < 1.96


def _confianca(atual: Soma, antes: Soma) -> str:
    if min(atual.iniciou, antes.iniciou) < AMOSTRA_MINIMA:
        return " [pouco dado: menos de 30 conversas em um dos períodos, trate como sinal]"
    return ""


async def _objetos(s: AsyncSession, conta: ContaAnuncio) -> dict[Any, ObjetoAnuncio]:
    objetos = await s.scalars(
        select(ObjetoAnuncio).where(
            ObjetoAnuncio.organizacao_id == conta.organizacao_id,
            ObjetoAnuncio.conta_id == conta.id,
        )
    )
    return {o.id: o for o in objetos}


async def _hoje(
    s: AsyncSession, conta: ContaAnuncio, objetos: dict, agora: datetime
) -> tuple[date, str]:
    """Data de referência: o dia seguinte ao último dado coletado (nunca compara semana
    incompleta com semana cheia). Devolve também o aviso para o texto."""
    anuncios = [o.id for o in objetos.values() if o.tipo.value == "anuncio"]
    ultimo = None
    if anuncios:
        ultimo = await s.scalar(
            select(func.max(MetricaDiaria.data)).where(
                MetricaDiaria.organizacao_id == conta.organizacao_id,
                MetricaDiaria.objeto_id.in_(anuncios),
            )
        )
    hoje = agora.date()
    if ultimo is None or ultimo >= hoje - timedelta(days=1):
        return hoje, ""
    return ultimo + timedelta(days=1), (
        f"ATENÇÃO: dados coletados só até {_data(ultimo)}. Os períodos abaixo terminam nesse "
        "dia, para comparar semanas completas. Diga isso ao gestor se ele perguntar de hoje."
    )


async def _metricas(
    s: AsyncSession, conta: ContaAnuncio, objetos: dict, desde: date, ate: date
) -> list[MetricaDiaria]:
    anuncios = [o.id for o in objetos.values() if o.tipo.value == "anuncio"]
    if not anuncios:
        return []
    return list(
        await s.scalars(
            select(MetricaDiaria).where(
                MetricaDiaria.organizacao_id == conta.organizacao_id,
                MetricaDiaria.objeto_id.in_(anuncios),
                MetricaDiaria.data >= desde,
                MetricaDiaria.data <= ate,
            )
        )
    )


CONVERSA_OTIMIZACAO = {"CONVERSATIONS", "REPLIES"}


def resultado_do_conjunto(conjunto: ObjetoAnuncio | None) -> tuple[str, str] | None:
    """(ação da Meta, nome) do resultado que o conjunto otimiza, como no Gerenciador."""
    if conjunto is None:
        return None
    d = conjunto.detalhes or {}
    evento = d.get("evento_otimizacao")
    if evento == "OFFSITE_CONVERSIONS":
        pixel = (d.get("objeto_promovido") or {}).get("custom_event_type")
        if not pixel:
            return None
        return (f"offsite_conversion.fb_pixel_{pixel.lower()}",
                NOME_EVENTO_PIXEL.get(pixel, f"eventos {pixel.lower()} do pixel"))  # fmt: skip
    return RESULTADO_POR_OTIMIZACAO.get(evento or "")


def _ancestral(o: ObjetoAnuncio, objetos: dict, tipo: str) -> ObjetoAnuncio | None:
    atual = o
    while atual is not None and atual.tipo.value != tipo:
        atual = objetos.get(atual.pai_id)
    return atual


def _linha_funil(nome: str, atual: Soma, antes: Soma) -> list[str]:
    linhas = [(f"{nome}: gasto {reais(antes.gasto)} → {reais(atual.gasto)} · conversas "
              f"iniciadas {inteiro(antes.iniciou)} → {inteiro(atual.iniciou)}")]  # fmt: skip
    if not (atual.iniciou or antes.iniciou):
        return linhas
    for rotulo, cont_a, cont_b in (
        ("responderam a primeira mensagem", atual.respondeu, antes.respondeu),
        ("mandaram 3 ou mais mensagens", atual.tres, antes.tres),
    ):
        ta, tb = _taxa(cont_a, atual.iniciou), _taxa(cont_b, antes.iniciou)
        if ta is None and tb is None:
            continue
        acaso = mesmo_patamar(cont_a, atual.iniciou, cont_b, antes.iniciou)
        linhas.append(
            f"  {rotulo}: {percentual(tb, casas=0) if tb is not None else '-'} → "
            f"{percentual(ta, casas=0) if ta is not None else '-'} "
            f"({inteiro(cont_b)} → {inteiro(cont_a)})"
            + (" · diferença cabe no acaso" if acaso else " · mudança real (95%)")
        )
    custo3 = atual.gasto / atual.tres if atual.tres else None
    custo3b = antes.gasto / antes.tres if antes.tres else None
    if custo3 or custo3b:
        linhas.append(f"  custo por conversa com 3+ mensagens: {reais(custo3b)} → {reais(custo3)}")
    linhas[0] += _confianca(atual, antes)
    return linhas


async def funil_da_conversa(
    s: AsyncSession, conta: ContaAnuncio, agora: datetime, dias: int = 7
) -> str:
    """Qualidade das conversas do WhatsApp por campanha e conjunto, período contra anterior."""
    objetos = await _objetos(s, conta)
    hoje, aviso = await _hoje(s, conta, objetos, agora)
    ini, fim = janela(hoje, dias)
    ini_b, fim_b = janela(hoje, dias, deslocamento=dias)
    metricas = await _metricas(s, conta, objetos, ini_b, fim)
    conta_a, conta_b = Soma(), Soma()
    camp: dict[str, list[Soma]] = defaultdict(lambda: [Soma(), Soma()])
    conj: dict[tuple[str, str], list[Soma]] = defaultdict(lambda: [Soma(), Soma()])
    for m in metricas:
        o = objetos.get(m.objeto_id)
        if o is None:
            continue
        conj_o = _ancestral(o, objetos, "conjunto")
        if (
            conj_o is None
            or (conj_o.detalhes or {}).get("evento_otimizacao") not in CONVERSA_OTIMIZACAO
        ):
            continue  # o funil da conversa só vale para o que otimiza por conversa
        atual = m.data >= ini
        (conta_a if atual else conta_b).add(m)
        c = _ancestral(o, objetos, "campanha")
        j = _ancestral(o, objetos, "conjunto")
        if c:
            camp[c.nome][0 if atual else 1].add(m)
        if c and j:
            conj[(c.nome, j.nome)][0 if atual else 1].add(m)
    linhas = [
        (
            f"FUNIL DA CONVERSA NO WHATSAPP ({conta.nome}) · {_data(ini_b)} a {_data(fim_b)} "
            f"→ {_data(ini)} a {_data(fim)}"
        ),
        (
            "Leitura: quem inicia conversa e some depois do primeiro 'oi' é curioso; quem manda "
            "3 ou mais mensagens está negociando. A taxa de 3+ mensagens é o melhor sinal de "
            "lead qualificado que existe dentro da Meta."
        ),
    ] + ([aviso] if aviso else [])
    if not (conta_a.iniciou or conta_b.iniciou):
        linhas.append("Nenhum conjunto desta conta otimiza por conversa no WhatsApp nesses "
                      "períodos: o funil da conversa não se aplica. Use os resultados que cada "
                      "conjunto otimiza (numeros_da_conta, tendencia_semanal).")  # fmt: skip
        return "\n".join(linhas)
    linhas += _linha_funil("CONTA", conta_a, conta_b)
    for nome, (a, b) in sorted(camp.items(), key=lambda x: -x[1][0].gasto):
        if a.iniciou or b.iniciou:
            linhas += ["", *_linha_funil(f"CAMPANHA {nome}", a, b)]
            for (cn, jn), (ja, jb) in sorted(conj.items(), key=lambda x: -x[1][0].gasto):
                if (
                    cn == nome
                    and (ja.iniciou or jb.iniciou)
                    and len([k for k in conj if k[0] == nome]) > 1
                ):
                    linhas += ["  " + x for x in _linha_funil(f"CONJUNTO {jn}", ja, jb)]
    return "\n".join(linhas)


TIPOS_ALTERACAO = {
    "update_campaign_budget": "orçamento da campanha",
    "update_ad_set_budget": "orçamento do conjunto",
    "update_ad_set_bid_strategy": "estratégia de lance",
    "update_ad_set_target_spec": "direcionamento do conjunto",
    "update_ad_set_optimization_goal": "meta de desempenho do conjunto",
    "update_ad_set_duration": "datas do conjunto",
    "update_ad_set_run_status": "status do conjunto",
    "update_campaign_run_status": "status da campanha",
    "update_ad_run_status": "status do anúncio",
    "update_ad_creative": "criativo do anúncio",
    "create_ad": "anúncio criado",
    "create_ad_set": "conjunto criado",
    "create_campaign_group": "campanha criada",
    "ad_account_update_spend_limit": "limite de gasto da conta",
    "ad_account_reset_spend_limit": "limite de gasto da conta zerado",
    "ad_account_update_status": "status da conta",
    "update_audience": "público alterado",
    "create_audience": "público criado",
    "first_delivery_event": "primeira entrega",
}
IGNORAR = {"ad_account_billing_charge", "update_ad_run_status_to_be_set_after_review",
           "ad_account_add_user_to_role", "ad_account_remove_user_from_role",
           "add_images", "edit_images"}  # fmt: skip


def _valor(v: Any) -> str:
    """Valor de uma alteração; dinheiro vem em centavos (1500 = R$ 15,00)."""
    if isinstance(v, dict):
        bruto = v.get("new_value", v.get("old_value", v.get("value", "")))
        if v.get("type") == "payment_amount" and isinstance(bruto, (int, float)):
            extra = v.get("additional_value") or ""
            return reais(bruto / 100) + (f" {extra.lower()}" if extra else "")
        v = bruto
    return str(v)[:60]


async def historico_de_alteracoes(
    s: AsyncSession, conta: ContaAnuncio, agora: datetime, dias: int = 30
) -> str:
    desde = agora - timedelta(days=dias)
    itens = list(
        await s.scalars(
            select(AlteracaoConta)
            .where(
                AlteracaoConta.organizacao_id == conta.organizacao_id,
                AlteracaoConta.conta_id == conta.id,
                AlteracaoConta.ocorrida_em >= desde,
            )
            .order_by(AlteracaoConta.ocorrida_em.desc())
        )
    )
    linhas = [
        f"HISTÓRICO DE ALTERAÇÕES ({conta.nome}) · últimos {dias} dias, mais recentes primeiro"
    ]
    relevantes = [x for x in itens if x.tipo not in IGNORAR]
    intermediarios = {"Processo pendente", "Análise pendente"}
    mostrados = 0
    for x in relevantes:
        if mostrados >= 40:
            break
        d = (x.detalhe or {}).get("dados") or {}
        antes, depois = d.get("old_value"), d.get("new_value")
        if _valor(depois) in intermediarios:
            continue  # passo intermediário da publicação; o estado final aparece na linha seguinte
        if x.tipo in ("update_ad_creative",):
            mudanca = ": imagem ou vídeo trocado"
        else:
            mudanca = f": {_valor(antes)} → {_valor(depois)}" if antes or depois else ""
        mostrados += 1
        objeto = (x.detalhe or {}).get("objeto_nome") or ""
        linhas.append(f"- {x.ocorrida_em:%d/%m %H:%M} · {x.autor or 'desconhecido'} · "
                      f"{TIPOS_ALTERACAO.get(x.tipo, x.tipo)}"
                      + (f" ({objeto})" if objeto else "") + mudanca)  # fmt: skip
    orcamento = [x for x in relevantes if "budget" in x.tipo or "spend_limit" in x.tipo]
    if not relevantes:
        linhas.append(f"- nenhuma alteração nos últimos {dias} dias")
    elif not orcamento:
        linhas.append(f"(nenhuma mudança de orçamento ou de limite de gasto em {dias} dias)")
    return "\n".join(linhas)


async def entrega_e_orcamento(
    s: AsyncSession, conta: ContaAnuncio, agora: datetime, dias: int = 7
) -> str:
    """A Meta gastou o que o orçamento diário permitia? Por campanha (CBO) ou conjunto."""
    objetos = await _objetos(s, conta)
    hoje, aviso = await _hoje(s, conta, objetos, agora)
    ini, fim = janela(hoje, dias)
    metricas = await _metricas(s, conta, objetos, ini, fim)
    gasto: dict[Any, Soma] = defaultdict(Soma)
    for m in metricas:
        o = objetos.get(m.objeto_id)
        if o is None:
            continue
        for tipo in ("conjunto", "campanha"):
            anc = _ancestral(o, objetos, tipo)
            if anc is not None:
                gasto[anc.id].add(m)
    linhas = [
        f"ENTREGA CONTRA ORÇAMENTO ({conta.nome}) · {_data(ini)} a {_data(fim)} ({dias} dias)"
    ]
    if aviso:
        linhas.append(aviso)
    for o in sorted(objetos.values(), key=lambda o: -(gasto[o.id].gasto)):
        if o.tipo.value not in ("campanha", "conjunto") or not o.orcamento:
            continue
        g = gasto[o.id]
        diario = (o.detalhes or {}).get("tipo_orcamento") in ("diario", "daily", None)
        if not g.gasto and o.status.lower() != "active":
            continue
        if diario:
            dias_ativos = max(len(g.dias_com_gasto), 1)
            media = g.gasto / dias_ativos
            uso = media / float(o.orcamento)
            leitura = ("entregou quase todo o orçamento" if uso >= 0.9
                       else "a Meta gastou menos do que o orçamento permitia (entrega limitada: "
                            "público pequeno, lance, criativo pouco competitivo ou anúncio em análise)")  # fmt: skip
            linhas.append(
                f"- {o.tipo.value.upper()} {o.nome} ({o.status.lower()}): orçamento diário "
                f"{reais(o.orcamento)} · gasto médio por dia com entrega {reais(media)} "
                f"({percentual(uso)} do orçamento) · {dias_ativos} de {dias} dias com gasto · "
                f"{leitura}"
            )
        else:
            linhas.append(f"- {o.tipo.value.upper()} {o.nome}: orçamento total {reais(o.orcamento)}"
                          f" · gasto no período {reais(g.gasto)}")  # fmt: skip
    if len(linhas) == 1:
        linhas.append("- nenhuma campanha ou conjunto com orçamento definido e ativo")
    return "\n".join(linhas)


async def tendencia_semanal(
    s: AsyncSession, conta: ContaAnuncio, agora: datetime, semanas: int = 8
) -> str:
    """Semana a semana, pelo resultado que cada conjunto otimiza: mostra se o período atual
    é normal para a conta ou fora da curva."""
    objetos = await _objetos(s, conta)
    hoje, aviso = await _hoje(s, conta, objetos, agora)
    ini_total = janela(hoje, 7, deslocamento=7 * (semanas - 1))[0]
    metricas = await _metricas(s, conta, objetos, ini_total, janela(hoje, 7)[1])
    semanas_ini = [janela(hoje, 7, deslocamento=7 * k) for k in range(semanas - 1, -1, -1)]
    geral = [Soma() for _ in semanas_ini]
    # por tipo de resultado: [gasto, resultados] por semana
    por_tipo: dict[str, list[list[float]]] = defaultdict(lambda: [[0.0, 0.0] for _ in semanas_ini])
    sem_resultado: dict[str, float] = defaultdict(float)
    for m in metricas:
        o = objetos.get(m.objeto_id)
        if o is None:
            continue
        k = next((i for i, (a, b) in enumerate(semanas_ini) if a <= m.data <= b), None)
        if k is None:
            continue
        geral[k].add(m)
        oficial = resultado_oficial(m)
        if oficial is not None:  # a coluna "Resultados" do Gerenciador
            nome, qtd = oficial
            por_tipo[nome][k][0] += float(m.gasto)
            por_tipo[nome][k][1] += qtd
            continue
        conj_o = _ancestral(o, objetos, "conjunto")
        r = resultado_do_conjunto(conj_o)
        if r is None:
            evento = (conj_o.detalhes or {}).get("evento_otimizacao") if conj_o else None
            sem_resultado[evento or "desconhecido"] += float(m.gasto)
            continue
        acao, nome = r
        qtd = m.impressoes if acao == "impressoes" else _acao(m.acoes or {}, acao)
        por_tipo[nome][k][0] += float(m.gasto)
        por_tipo[nome][k][1] += qtd
    linhas = [
        f"TENDÊNCIA SEMANAL ({conta.nome}) · {semanas} semanas, da mais antiga à mais recente"
    ]
    if aviso:
        linhas.append(aviso)
    linhas.append("GERAL (semana: gasto · taxa de cliques no link · custo por mil impressões)")
    for (a, b), x in zip(semanas_ini, geral, strict=True):
        linhas.append(
            f"- {_data(a)} a {_data(b)}: {reais(x.gasto)} · "
            f"{percentual(_taxa(x.cliques_link, x.impressoes), casas=2) if x.impressoes else '-'} · "
            f"{reais(x.gasto / x.impressoes * 1000) if x.impressoes else '-'}"
        )
    for nome, serie in sorted(por_tipo.items(), key=lambda t: -sum(g for g, _ in t[1])):
        linhas.append(f"RESULTADO: {nome} (semana: resultados · custo por resultado · gasto dos "
                      "conjuntos que otimizam por isso)")  # fmt: skip
        custos = []
        for (a, b), (g, q) in zip(semanas_ini, serie, strict=True):
            custo = g / q if q else None
            if custo:
                custos.append(custo)
            linhas.append(f"- {_data(a)} a {_data(b)}: {inteiro(q)} · {reais(custo)} · {reais(g)}")
        if len(custos) >= 4:
            linhas.append(f"  faixa normal do custo por resultado nessas semanas: "
                          f"{reais(min(custos))} a {reais(max(custos))}")  # fmt: skip
    for evento, g in sem_resultado.items():
        linhas.append(f"(gasto de {reais(g)} em conjuntos que otimizam {evento}: a Meta não "
                      "informa esse resultado na coleta atual; não calcule custo por resultado "
                      "deles)")  # fmt: skip
    return "\n".join(linhas)


# --- resultado oficial do Gerenciador (coluna "Resultados") ---

NOMES_INDICADOR = {
    "messaging_conversation_started_7d": "conversas iniciadas",
    "profile_visit_view": "visitas ao perfil",
    "lead": "leads",
    "lead_grouped": "leads",
    "fb_pixel_lead": "leads do site",
    "purchase": "compras",
    "fb_pixel_purchase": "compras no site",
    "omni_purchase": "compras",
    "link_click": "cliques no link",
    "landing_page_view": "visualizações da página",
    "reach": "pessoas alcançadas",
    "video_thruplay_watched_actions": "reproduções do vídeo (ThruPlay)",
    "post_engagement": "engajamentos com a publicação",
    "page_like": "curtidas na página",
    "complete_registration": "cadastros",
    "fb_pixel_complete_registration": "cadastros no site",
    "fb_pixel_add_to_cart": "adições ao carrinho",
    "fb_pixel_initiate_checkout": "inícios de finalização de compra",
    "fb_pixel_custom": "conversões personalizadas",
}


def nome_indicador(indicador: str | None) -> str:
    """Nome em português do indicador de resultado da Meta."""
    if not indicador:
        return "resultado não informado"
    chave = indicador.split(":")[-1].split(".")[-1]
    return NOMES_INDICADOR.get(chave, chave.replace("_", " "))


def resultado_oficial(m: MetricaDiaria) -> tuple[str, float] | None:
    r = (m.acoes or {}).get("resultado")
    if not r or not r.get("indicador"):
        return None
    try:
        return nome_indicador(r["indicador"]), float(r.get("valor") or 0)
    except (TypeError, ValueError):
        return None


# --- quebras: idade e gênero, posicionamento, região, horário ---

DIMENSOES = {
    "idade_genero": "idade e gênero",
    "posicionamento": "posicionamento (plataforma · local)",
    "regiao": "região",
    "horario": "horário do dia",
}
MINIMO_RESULTADOS_SEGMENTO = 10


async def quebras_do_resultado(
    s: AsyncSession, conta: ContaAnuncio, dimensao: str | None = None, campanha: str | None = None
) -> str:
    """Onde a verba vai e onde o resultado sai, por segmento, nos últimos 30 dias coletados.
    Cada segmento é comparado ao resto da conta (resultados por impressão): a saída diz se a
    diferença é real ou cabe no acaso."""
    from agente_trafego.grafos.comando.nos.resolver import normalizar

    filtros = [MetricaSegmentada.organizacao_id == conta.organizacao_id,
               MetricaSegmentada.conta_id == conta.id]  # fmt: skip
    if dimensao:
        if dimensao not in DIMENSOES:
            raise ValueError(f"dimensão desconhecida; use uma de: {', '.join(DIMENSOES)}")
        filtros.append(MetricaSegmentada.dimensao == dimensao)
    linhas_db = list(await s.scalars(select(MetricaSegmentada).where(*filtros)))
    objetos = await _objetos(s, conta)
    nomes_campanha = {o.externo_id: o.nome for o in objetos.values() if o.tipo.value == "campanha"}
    if campanha:
        alvo = normalizar(campanha)
        ids = {i for i, n in nomes_campanha.items() if alvo in normalizar(n) or i == campanha}
        if not ids:
            raise ValueError("não achei essa campanha nas quebras")
        linhas_db = [q for q in linhas_db if q.campanha_externo_id in ids]
    if not linhas_db:
        return ("QUEBRAS: nenhuma quebra coletada para essa conta ou filtro. Rode a coleta "
                "de novo para buscar idade, posicionamento, região e horário.")  # fmt: skip
    ini, fim = min(q.inicio for q in linhas_db), max(q.fim for q in linhas_db)
    saida = [f"QUEBRAS DO RESULTADO ({conta.nome}) · {_data(ini)} a {_data(fim)}"
             + (f" · campanha: {campanha}" if campanha else " · todas as campanhas")]  # fmt: skip
    for dim in [d for d in DIMENSOES if d in {q.dimensao for q in linhas_db}]:
        # agrupa por tipo de resultado, para não misturar conversa com visita ao perfil
        por_ind: dict[str, dict[str, list[float]]] = defaultdict(
            lambda: defaultdict(lambda: [0.0, 0, 0, 0.0])
        )
        gasto_sem_resultado = 0.0
        for q in linhas_db:
            if q.dimensao != dim:
                continue
            if q.indicador is None:
                gasto_sem_resultado += float(q.gasto)
                continue
            v = por_ind[nome_indicador(q.indicador)][q.valor]
            v[0] += float(q.gasto)
            v[1] += q.impressoes
            v[2] += q.cliques_link
            v[3] += float(q.resultados or 0)
        saida.append(f"\n{DIMENSOES[dim].upper()}")
        for ind, segs in sorted(por_ind.items(), key=lambda t: -sum(v[0] for v in t[1].values())):
            g_tot = sum(v[0] for v in segs.values())
            r_tot = sum(v[3] for v in segs.values())
            if not g_tot:
                continue
            custo_tot = g_tot / r_tot if r_tot else None
            saida.append(f"Resultado: {ind} · total {inteiro(r_tot)} a {reais(custo_tot)} cada "
                         f"(segmento: % da verba · gasto · taxa de cliques no link · resultados · "
                         f"custo por resultado · leitura)")  # fmt: skip
            ordem = sorted(segs.items(), key=lambda t: -t[1][0])
            for valor, (g, imp, cl, r) in ordem[:12]:
                if g < g_tot * 0.01:
                    continue
                custo = g / r if r else None
                if r + (r_tot - r) == 0:
                    leitura = "sem resultados"
                elif r < MINIMO_RESULTADOS_SEGMENTO and g < (custo_tot or g) * 3:
                    leitura = "pouco dado"
                else:
                    leitura = {
                        0: "no padrão da conta (diferença cabe no acaso)",
                        1: "MAIS BARATO que o resto (diferença real)",
                        -1: "MAIS CARO que o resto (diferença real)",
                    }[custo_comparado(g, r, g_tot - g, r_tot - r)]
                saida.append(
                    f"- {valor}: {percentual(g / g_tot)} · {reais(g)} · "
                    f"{percentual(_taxa(cl, imp), casas=2) if imp else '-'} · {inteiro(r)} · "
                    f"{reais(custo)} · {leitura}"
                )
            if len(ordem) > 12:
                resto = sum(v[0] for _, v in ordem[12:])
                saida.append(f"- outros {len(ordem) - 12} segmentos: {reais(resto)}")
        if gasto_sem_resultado:
            saida.append(
                f"(gasto de {reais(gasto_sem_resultado)} sem resultado informado pela Meta nessa quebra)"
            )
    saida.append(
        "Leitura: segmento com 'diferença real' e verba relevante é onde agir (excluir, "
        "separar em conjunto próprio ou ajustar lance). 'Pouco dado' é sinal, não conclusão."
    )
    return "\n".join(saida)


def custo_comparado(gasto: float, resultados: float, gasto_resto: float, res_resto: float) -> int:
    """Compara o custo por resultado de um segmento com o do resto (95%).

    Se o segmento custasse o mesmo que o resto, com o gasto dele teria `esperado` resultados;
    resultados seguem contagem de Poisson, então o desvio padrão é a raiz do esperado.
    Devolve 1 (mais barato), -1 (mais caro) ou 0 (a diferença cabe no acaso)."""
    if gasto <= 0 or gasto_resto <= 0 or res_resto <= 0:
        return 0
    esperado = gasto * res_resto / gasto_resto
    z = (resultados - esperado) / math.sqrt(esperado)
    if abs(z) < 1.96:
        return 0
    return 1 if z > 0 else -1


# --- vídeo, relevância e aprendizado ---


async def retencao_do_video(
    s: AsyncSession, conta: ContaAnuncio, agora: datetime, dias: int
) -> str:
    """Quantos começam a assistir e até onde vão, por anúncio de vídeo."""
    objetos = await _objetos(s, conta)
    hoje, aviso = await _hoje(s, conta, objetos, agora)
    ini, fim = janela(hoje, dias)
    soma: dict[Any, list[float]] = defaultdict(lambda: [0.0] * 8)
    chaves = ["inicio", "p25", "p50", "p75", "p100", "thruplay"]
    for m in await _metricas(s, conta, objetos, ini, fim):
        v = (m.acoes or {}).get("video")
        if not v:
            continue
        x = soma[m.objeto_id]
        for i, k in enumerate(chaves):
            x[i] += float(v.get(k) or 0)
        # "inicio" da Meta conta até o vídeo que toca sozinho; o gancho é a visualização de
        # 3 segundos (ação video_view).
        x[0] += _acao(m.acoes or {}, "video_view") - float(v.get("inicio") or 0)
        x[6] += m.impressoes
        x[7] += float(m.gasto)
    linhas = [f"RETENÇÃO DO VÍDEO ({conta.nome}) · {_data(ini)} a {_data(fim)}"]
    if aviso:
        linhas.append(aviso)
    if not soma:
        return "\n".join(linhas + ["Nenhum anúncio de vídeo com reprodução no período."])
    linhas.append("(anúncio: impressões · assistiram 3 segundos / impressões (taxa de gancho) · "
                  "chegaram a 25% · 50% · 75% · 100%, sobre quem assistiu 3 segundos · "
                  "ThruPlays · gasto)")  # fmt: skip
    for oid, x in sorted(soma.items(), key=lambda t: -t[1][6])[:10]:
        o = objetos.get(oid)
        ini_v = x[0]
        pct = [percentual(v / ini_v) if ini_v else "-" for v in x[1:5]]
        pouco = " [pouco dado]" if ini_v < 100 else ""
        linhas.append(
            f"- {o.nome if o else '?'}: {inteiro(x[6])} · {percentual(_taxa(ini_v, x[6]))} · "
            f"{pct[0]} · {pct[1]} · {pct[2]} · {pct[3]} · {inteiro(x[5])} · "
            f"{reais(x[7])}{pouco}"
        )
    linhas.append(
        "Leitura: taxa de gancho baixa = os primeiros segundos não prendem. Prendem mas caem "
        "antes de 25% = o conteúdo não segura. Compare os anúncios da própria conta entre si, "
        "não com uma régua fixa."
    )
    return "\n".join(linhas)


RANKING = {
    "ABOVE_AVERAGE": "acima da média",
    "AVERAGE": "na média",
    "BELOW_AVERAGE_35": "abaixo da média (entre os 35% piores)",
    "BELOW_AVERAGE_20": "abaixo da média (entre os 20% piores)",
    "BELOW_AVERAGE_10": "abaixo da média (entre os 10% piores)",
    "UNKNOWN": "sem nota (volume insuficiente)",
}
APRENDIZADO = {
    "LEARNING": "em fase de aprendizado",
    "SUCCESS": "aprendizado concluído",
    "FAIL": "aprendizado limitado (poucos resultados para a Meta otimizar)",
}


async def relevancia_e_aprendizado(s: AsyncSession, conta: ContaAnuncio) -> str:
    """Notas de relevância dos anúncios (últimos 7 dias, comparadas a concorrentes) e fase de
    aprendizado e problemas de entrega dos conjuntos ativos."""
    objetos = await _objetos(s, conta)
    ativos = [o for o in objetos.values() if o.status.lower() == "active"]
    linhas = [f"RELEVÂNCIA E APRENDIZADO ({conta.nome})"]
    conjuntos = [o for o in ativos if o.tipo.value == "conjunto"]
    linhas.append(
        "CONJUNTOS ATIVOS (fase de aprendizado · problemas de entrega informados pela Meta)"
    )
    contagem: dict[str, int] = defaultdict(int)
    for c in conjuntos:
        d = c.detalhes or {}
        fase = APRENDIZADO.get(d.get("fase_aprendizado") or "", "fora da fase de aprendizado")
        problemas = "; ".join(p.get("resumo") or p.get("mensagem") or "?"
                              for p in d.get("problemas_entrega") or []) or "nenhum"  # fmt: skip
        contagem[f"{c.nome}: {fase} · {problemas}"] += 1
    for linha, n in contagem.items():
        linhas.append(f"- {linha}" + (f" ({n} conjuntos com esse nome)" if n > 1 else ""))
    if not conjuntos:
        linhas.append("- nenhum conjunto ativo")
    notas = [(o, (o.detalhes or {}).get("relevancia")) for o in objetos.values()
             if o.tipo.value == "anuncio" and (o.detalhes or {}).get("relevancia")]  # fmt: skip
    if notas:
        r0 = notas[0][1]
        linhas.append(f"ANÚNCIOS · notas de {r0.get('inicio', '?')[8:10]}/{r0.get('inicio', '?')[5:7]} "
                      f"a {r0.get('fim', '?')[8:10]}/{r0.get('fim', '?')[5:7]} (qualidade · "
                      "engajamento · conversão · impressões)")  # fmt: skip
        notas.sort(key=lambda t: -(t[1].get("impressoes") or 0))
        for o, r in notas[:12]:
            linhas.append(f"- {o.nome}: {RANKING.get(r.get('qualidade'), r.get('qualidade'))} · "
                          f"{RANKING.get(r.get('engajamento'), r.get('engajamento'))} · "
                          f"{RANKING.get(r.get('conversao'), r.get('conversao'))} · "
                          f"{inteiro(r.get('impressoes') or 0)}")  # fmt: skip
        linhas.append(
            "Leitura: qualidade baixa = criativo percebido como ruim ou enganoso; "
            "engajamento baixo = não chama atenção; conversão baixa = atrai quem não "
            "converte. A Meta só dá nota com volume; 'sem nota' não é nota ruim."
        )
    else:
        linhas.append(
            "ANÚNCIOS: nenhuma nota de relevância coletada (volume baixo ou coleta antiga)."
        )
    return "\n".join(linhas)


def _um_decimal(x) -> str:
    return f"{x:.1f}".replace(".", ",")


async def saude_e_reprovacoes(s: AsyncSession, conta: ContaAnuncio, agora: datetime) -> str:
    """Saldo pré-pago, limite de gasto, bloqueio e anúncios reprovados ou com problema."""
    from decimal import Decimal

    from agente_trafego.saude import decimal, dica_reprovacao, texto_motivo_desativacao

    objetos = await _objetos(s, conta)
    hoje, _ = await _hoje(s, conta, objetos, agora)
    ini, fim = janela(hoje, 7)
    gasto7 = sum((m.gasto for m in await _metricas(s, conta, objetos, ini, fim)), Decimal(0))
    media = gasto7 / 7
    saude = conta.saude or {}
    linhas = [f"SAÚDE DA CONTA ({conta.nome})", f"- situação na Meta: {conta.status.value}"]
    motivo = texto_motivo_desativacao(saude)
    if motivo:
        linhas.append(f"- motivo do bloqueio informado pela Meta: {motivo}")
    if not saude:
        linhas.append("- forma de pagamento e limite ainda não lidos (entram na próxima coleta)")
    else:
        lida = saude.get("lida_em", "")[:10]
        linhas.append(f"- gasto médio por dia, últimos 7 dias completos: {reais(media)}")
        saldo = decimal(saude, "saldo")
        if saude.get("pre_paga"):
            if saldo is None:
                linhas.append("- conta pré-paga (Pix ou boleto); a Meta não informou o saldo")
            else:
                dias = (
                    f", dá para uns {_um_decimal(saldo / media)} dias no ritmo atual"
                    if media
                    else ""
                )
                linhas.append(f"- conta pré-paga: saldo de {reais(saldo)} (lido em {lida}){dias}")
        else:
            linhas.append("- pagamento pós-pago (cartão ou faturamento); sem saldo a acabar")
        limite, gasto = decimal(saude, "limite"), decimal(saude, "gasto_no_limite")
        if limite:
            uso = (gasto or 0) / limite
            resta = max(limite - (gasto or 0), Decimal(0))
            dias = (
                f", acaba em uns {_um_decimal(resta / media)} dias no ritmo atual" if media else ""
            )
            linhas.append(f"- limite de gasto da conta: {reais(gasto or 0)} de {reais(limite)} "
                          f"({percentual(float(uso))}){dias}")  # fmt: skip
        else:
            linhas.append("- sem limite de gasto da conta")
    problemas = []
    for o in objetos.values():
        if o.tipo.value != "anuncio":
            continue
        d = o.detalhes or {}
        if o.status.lower() == "disapproved":
            for m in d.get("motivo_reprovacao") or [{}]:
                cat = m.get("categoria")
                dica = dica_reprovacao(cat)
                problemas.append(
                    f'- REPROVADO "{o.nome}": categoria {cat or "não informada"}'
                    + (f" · texto da Meta: {m['texto']}" if m.get("texto") else "")
                    + (f" · o que costuma causar: {dica}" if dica else "")
                )
        elif d.get("problemas_entrega") and o.status.lower() == "with_issues":
            for p in d["problemas_entrega"]:
                problemas.append(
                    f'- COM PROBLEMA "{o.nome}": {p.get("mensagem") or p.get("resumo")}'
                )
    linhas.append("ANÚNCIOS REPROVADOS OU COM PROBLEMA")
    linhas += problemas or ["- nenhum"]
    if problemas:
        linhas.append("Para apontar a frase ou a imagem que provavelmente causou a reprovação, "
                      "leia o anúncio com textos_dos_anuncios ou ver_criativo. Nunca sugira "
                      "esconder o conteúdo da revisão; os caminhos são corrigir e subir de novo "
                      "(pausado) ou pedir revisão em Qualidade da Conta.")  # fmt: skip
    return "\n".join(linhas)
