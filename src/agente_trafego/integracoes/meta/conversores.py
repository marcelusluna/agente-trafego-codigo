"""Conversão das respostas da Graph API para os tipos de `integracoes/base.py`.

Funções puras, sem rede, para serem testadas com respostas gravadas. Toda regra sobre o
formato da Meta (centavos, nomes de ações, status) fica aqui.
"""

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from agente_trafego.integracoes.base import (
    AlteracaoConta,
    CriativoDados,
    MetricaDiaria,
    MetricaSegmentada,
    ObjetoAnuncioDados,
    RelevanciaAnuncio,
    SinalRastreamento,
    TipoObjeto,
)
from agente_trafego.saude import motivos_reprovacao

# Moedas sem casas decimais: a Meta manda o valor inteiro, não em centavos.
MOEDAS_SEM_CENTAVOS = {
    "CLP", "COP", "CRC", "HUF", "ISK", "IDR", "JPY", "KRW", "PYG", "TWD", "VND",
}  # fmt: skip


def fator_moeda(moeda: str) -> Decimal:
    return Decimal(1) if moeda.upper() in MOEDAS_SEM_CENTAVOS else Decimal(100)


def de_centavos(valor: Any, moeda: str) -> Decimal | None:
    if valor in (None, "", "0", 0):
        return None
    return (Decimal(str(valor)) / fator_moeda(moeda)).quantize(Decimal("0.01"))


def para_centavos(valor: Decimal, moeda: str) -> int:
    return int((valor * fator_moeda(moeda)).quantize(Decimal(1)))


def _status(d: dict) -> str:
    return str(d.get("effective_status") or d.get("status") or "desconhecido").lower()


def _orcamento(d: dict, moeda: str) -> tuple[Decimal | None, str | None]:
    if (v := de_centavos(d.get("daily_budget"), moeda)) is not None:
        return v, "diario"
    if (v := de_centavos(d.get("lifetime_budget"), moeda)) is not None:
        return v, "vitalicio"
    return None, None


def _sem_vazios(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


# --- estrutura ---


def converter_campanha(d: dict, moeda: str) -> ObjetoAnuncioDados:
    orcamento, tipo = _orcamento(d, moeda)
    return ObjetoAnuncioDados(
        tipo=TipoObjeto.CAMPANHA,
        externo_id=d["id"],
        pai_externo_id=None,
        nome=d.get("name") or "(sem nome)",
        status=_status(d),
        orcamento=orcamento,
        detalhes=_sem_vazios(
            {
                "tipo_orcamento": tipo,
                "objetivo": d.get("objective"),
                "estrategia_lance": d.get("bid_strategy"),
                "tipo_compra": d.get("buying_type"),
                "categorias_especiais": d.get("special_ad_categories"),
                "inicio": d.get("start_time"),
                "fim": d.get("stop_time"),
            }
        ),
    )


def converter_conjunto(d: dict, moeda: str) -> ObjetoAnuncioDados:
    orcamento, tipo = _orcamento(d, moeda)
    aprendizado = d.get("learning_stage_info") or {}
    return ObjetoAnuncioDados(
        tipo=TipoObjeto.CONJUNTO,
        externo_id=d["id"],
        pai_externo_id=d.get("campaign_id"),
        nome=d.get("name") or "(sem nome)",
        status=_status(d),
        orcamento=orcamento,
        detalhes=_sem_vazios(
            {
                "tipo_orcamento": tipo,
                "evento_otimizacao": d.get("optimization_goal"),
                "evento_cobranca": d.get("billing_event"),
                "estrategia_lance": d.get("bid_strategy"),
                "lance": str(v) if (v := de_centavos(d.get("bid_amount"), moeda)) else None,
                "objeto_promovido": d.get("promoted_object"),
                "janela_atribuicao": d.get("attribution_spec"),
                "tipo_destino": d.get("destination_type"),
                "publico": d.get("targeting"),
                "fase_aprendizado": aprendizado.get("status"),
                "ultima_edicao_relevante": aprendizado.get("last_sig_edit_ts"),
                "problemas_entrega": [
                    _sem_vazios(
                        {
                            "nivel": i.get("level"),
                            "resumo": i.get("error_summary"),
                            "mensagem": i.get("error_message"),
                        }
                    )
                    for i in d.get("issues_info") or []
                ],
                "inicio": d.get("start_time"),
                "fim": d.get("end_time"),
            }
        ),
    )


def _url_destino(criativo: dict) -> str | None:
    if criativo.get("link_url"):
        return criativo["link_url"]
    spec = criativo.get("object_story_spec") or {}
    link = spec.get("link_data") or {}
    video = spec.get("video_data") or {}
    cta = (link.get("call_to_action") or video.get("call_to_action") or {}).get("value") or {}
    return link.get("link") or cta.get("link")


def converter_anuncio(d: dict) -> ObjetoAnuncioDados:
    criativo = d.get("creative") or {}
    return ObjetoAnuncioDados(
        tipo=TipoObjeto.ANUNCIO,
        externo_id=d["id"],
        pai_externo_id=d.get("adset_id"),
        nome=d.get("name") or "(sem nome)",
        status=_status(d),
        detalhes=_sem_vazios(
            {
                "url_destino": _url_destino(criativo),
                "criativo_id": criativo.get("id"),
                "miniatura": criativo.get("image_url") or criativo.get("thumbnail_url"),
                "campanha_id": d.get("campaign_id"),
                "motivo_reprovacao": motivos_reprovacao(d),
                "problemas_entrega": [
                    _sem_vazios(
                        {"resumo": i.get("error_summary"), "mensagem": i.get("error_message")}
                    )
                    for i in d.get("issues_info") or []
                ],
            }
        ),
    )


def _primeiro(*valores: Any) -> Any:
    return next((v for v in valores if v), None)


def converter_criativo(anuncio: dict) -> CriativoDados | None:
    c = anuncio.get("creative")
    if not c:
        return None
    spec = c.get("object_story_spec") or {}
    link = spec.get("link_data") or {}
    video = spec.get("video_data") or {}
    feed = c.get("asset_feed_spec") or {}

    def do_feed(chave: str) -> str | None:
        itens = feed.get(chave) or []
        return itens[0].get("text") if itens and isinstance(itens[0], dict) else None

    cta = _primeiro(
        c.get("call_to_action_type"),
        (link.get("call_to_action") or {}).get("type"),
        (video.get("call_to_action") or {}).get("type"),
        (feed.get("call_to_action_types") or [None])[0],
    )
    if c.get("video_id") or video:
        tipo, midia = "video", _primeiro(c.get("video_id"), video.get("video_id"))
    elif link.get("child_attachments"):
        tipo, midia = "carrossel", None
    elif c.get("image_url") or link.get("picture") or c.get("image_hash"):
        tipo, midia = "imagem", _primeiro(c.get("image_url"), link.get("picture"))
    else:
        tipo, midia = c.get("object_type"), None
    return CriativoDados(
        anuncio_externo_id=anuncio["id"],
        criativo_externo_id=c.get("id"),
        texto_principal=_primeiro(
            c.get("body"), link.get("message"), video.get("message"), do_feed("bodies")
        ),
        titulo=_primeiro(c.get("title"), link.get("name"), video.get("title"), do_feed("titles")),
        descricao=_primeiro(
            link.get("description"), video.get("link_description"), do_feed("descriptions")
        ),
        chamada=cta,
        tipo_midia=(tipo or "").lower() or None,
        midia_ref=_primeiro(midia, c.get("thumbnail_url")),
    )


# --- métricas ---

# Conversão principal, na ordem de preferência; em cada grupo vale o primeiro tipo
# presente (os tipos de um grupo se sobrepõem, somá-los contaria em dobro).
CONVERSAO_PRINCIPAL = [
    ("omni_purchase", "purchase", "offsite_conversion.fb_pixel_purchase"),
    ("lead", "onsite_conversion.lead_grouped", "offsite_conversion.fb_pixel_lead"),
    ("onsite_conversion.messaging_conversation_started_7d",),
]


def _acoes(lista: list[dict] | None) -> dict[str, Decimal]:
    return {a["action_type"]: Decimal(str(a.get("value", 0))) for a in lista or []}


def conversao_principal(acoes: dict[str, Decimal], valores: dict[str, Decimal]):
    for grupo in CONVERSAO_PRINCIPAL:
        for tipo in grupo:
            if tipo in acoes:
                return tipo, acoes[tipo], valores.get(tipo, Decimal(0))
    return None, Decimal(0), Decimal(0)


def converter_metrica(d: dict) -> MetricaDiaria:
    acoes = _acoes(d.get("actions"))
    valores = _acoes(d.get("action_values"))
    tipo, conversoes, receita = conversao_principal(acoes, valores)
    return MetricaDiaria(
        anuncio_externo_id=d["ad_id"],
        data=date.fromisoformat(d["date_start"]),
        gasto=Decimal(str(d.get("spend") or 0)),
        impressoes=int(d.get("impressions") or 0),
        alcance=int(d.get("reach") or 0),
        cliques=int(d.get("clicks") or 0),
        cliques_link=int(d.get("inline_link_clicks") or 0),
        conversoes=conversoes,
        receita=receita,
        acoes={
            "conversao_principal": tipo,
            "acoes": {k: str(v) for k, v in acoes.items()},
            "valores": {k: str(v) for k, v in valores.items()},
        }
        | _sem_vazios({"resultado": resultado_oficial(d.get("results")), "video": _video(d)}),
        conjunto_externo_id=d.get("adset_id"),
        campanha_externo_id=d.get("campaign_id"),
        nomes=_sem_vazios(
            {
                "anuncio": d.get("ad_name"),
                "conjunto": d.get("adset_name"),
                "campanha": d.get("campaign_name"),
            }
        ),
    )


def resultado_oficial(results: list[dict] | None) -> dict[str, str] | None:
    """A coluna "Resultados" do Gerenciador: o indicador e a quantidade (0 se a Meta não
    mandar valor, que é como ela informa dia sem resultado)."""
    if not results:
        return None
    r = results[0]
    indicador = r.get("indicator")
    if not indicador:
        return None
    valores = r.get("values") or []
    valor = sum(Decimal(str(v.get("value", 0))) for v in valores[:1])
    return {"indicador": indicador, "valor": str(valor)}


CAMPOS_VIDEO = {
    "video_play_actions": "inicio",
    "video_p25_watched_actions": "p25",
    "video_p50_watched_actions": "p50",
    "video_p75_watched_actions": "p75",
    "video_p100_watched_actions": "p100",
    "video_thruplay_watched_actions": "thruplay",
}


def _video(d: dict) -> dict[str, str] | None:
    """Retenção do vídeo: quantas reproduções chegaram a cada ponto."""
    saida = {}
    for campo, nome in CAMPOS_VIDEO.items():
        total = sum(Decimal(str(a.get("value", 0))) for a in d.get(campo) or [])
        if total:
            saida[nome] = str(total)
    return saida or None


def converter_relevancia(d: dict) -> RelevanciaAnuncio:
    return RelevanciaAnuncio(
        anuncio_externo_id=d["ad_id"],
        inicio=date.fromisoformat(d["date_start"]),
        fim=date.fromisoformat(d["date_stop"]),
        qualidade=d.get("quality_ranking"),
        engajamento=d.get("engagement_rate_ranking"),
        conversao=d.get("conversion_rate_ranking"),
        impressoes=int(d.get("impressions") or 0),
    )


GENEROS = {"male": "homens", "female": "mulheres", "unknown": "gênero desconhecido"}
QUEBRAS = {
    "idade_genero": "age,gender",
    "posicionamento": "publisher_platform,platform_position",
    "regiao": "region",
    "horario": "hourly_stats_aggregated_by_advertiser_time_zone",
}


def converter_segmento(d: dict, dimensao: str) -> MetricaSegmentada:
    if dimensao == "idade_genero":
        valor = f"{d.get('age', '?')} · {GENEROS.get(d.get('gender', ''), d.get('gender', '?'))}"
    elif dimensao == "posicionamento":
        valor = f"{d.get('publisher_platform', '?')} · {d.get('platform_position', '?')}"
    elif dimensao == "regiao":
        valor = d.get("region") or "?"
    else:
        hora = (d.get("hourly_stats_aggregated_by_advertiser_time_zone") or "?")[:2]
        valor = f"{hora}h"
    oficial = resultado_oficial(d.get("results"))
    return MetricaSegmentada(
        campanha_externo_id=d["campaign_id"],
        dimensao=dimensao,
        valor=valor,
        inicio=date.fromisoformat(d["date_start"]),
        fim=date.fromisoformat(d["date_stop"]),
        gasto=Decimal(str(d.get("spend") or 0)),
        impressoes=int(d.get("impressions") or 0),
        cliques_link=int(d.get("inline_link_clicks") or 0),
        resultados=Decimal(oficial["valor"]) if oficial else None,
        indicador=oficial["indicador"] if oficial else None,
    )


# --- rastreamento ---

ORIGENS = {"browser": "navegador", "server": "servidor", "app": "app", "offline": "offline"}


def converter_stats_pixel(
    pixel_id: str, resposta: list[dict], quebra: str
) -> list[SinalRastreamento]:
    """Soma por dia as contagens horárias de `/{pixel}/stats`.

    `quebra` = "event" (por evento, origem "todas") ou "event_source" (por origem).
    """
    soma: dict[tuple[date, str, str], int] = {}
    for bloco in resposta:
        dia = datetime.fromisoformat(bloco["start_time"]).date()
        for item in bloco.get("data") or []:
            valor = str(item.get("value") or "desconhecido")
            if quebra == "event":
                chave = (dia, valor, "todas")
            else:
                chave = (dia, "*", ORIGENS.get(valor.lower(), valor.lower()))
            soma[chave] = soma.get(chave, 0) + int(item.get("count") or 0)
    return [
        SinalRastreamento(data=d, pixel_id=pixel_id, evento=e, origem=o, quantidade=q)
        for (d, e, o), q in sorted(soma.items())
    ]


# --- histórico de atividades ---


def converter_atividade(d: dict) -> AlteracaoConta:
    extra = d.get("extra_data")
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except ValueError:
            extra = {"texto": extra}
    # A Meta não dá id às atividades: o id é um hash dos campos que identificam o evento.
    # `extra_data` fica de fora porque a Meta devolve o mesmo evento com ele variando
    # entre chamadas (ordem interna), o que duplicaria a atividade a cada coleta.
    chave = json.dumps(
        [d.get("event_time"), d.get("event_type"), d.get("object_id"), d.get("actor_id"),
         d.get("application_id")],
    )  # fmt: skip
    return AlteracaoConta(
        externo_id=hashlib.sha256(chave.encode()).hexdigest()[:40],
        autor=d.get("actor_name"),
        tipo=d.get("event_type") or "desconhecido",
        detalhe=_sem_vazios(
            {
                "descricao": d.get("translated_event_type"),
                "autor_id": d.get("actor_id"),
                "app_id": d.get("application_id"),
                "app_nome": d.get("application_name"),
                "objeto_id": d.get("object_id"),
                "objeto_nome": d.get("object_name"),
                "objeto_tipo": d.get("object_type"),
                "dados": extra,
            }
        ),
        ocorrida_em=datetime.fromisoformat(d["event_time"]),
    )
