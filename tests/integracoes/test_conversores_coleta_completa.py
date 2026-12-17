"""Conversores da coleta completa: resultado oficial, vídeo, quebras, relevância e entrega.

Payloads no formato real da Graph API (gravados em 10/12/2026 e anonimizados)."""

from datetime import date
from decimal import Decimal

from agente_trafego.integracoes.meta import conversores as conv


def test_resultado_oficial_e_video_entram_nas_acoes():
    m = conv.converter_metrica({
        "ad_id": "1", "date_start": "2026-12-07", "spend": "4.15", "impressions": "500",
        "results": [{"indicator": "profile_visit_view", "values": [{"value": "20"}]}],
        "video_play_actions": [{"action_type": "video_view", "value": "584"}],
        "video_p25_watched_actions": [{"action_type": "video_view", "value": "28"}],
        "video_p100_watched_actions": [{"action_type": "video_view", "value": "8"}],
    })  # fmt: skip
    assert m.acoes["resultado"] == {"indicador": "profile_visit_view", "valor": "20"}
    assert m.acoes["video"] == {"inicio": "584", "p25": "28", "p100": "8"}


def test_dia_sem_resultado_vale_zero():
    """A Meta manda o indicador sem `values` quando o dia não teve resultado."""
    m = conv.converter_metrica({
        "ad_id": "1", "date_start": "2026-12-07", "spend": "0.93",
        "results": [{"indicator": "actions:onsite_conversion.messaging_conversation_started_7d"}],
    })  # fmt: skip
    assert m.acoes["resultado"]["valor"] == "0"
    assert "video" not in m.acoes


def test_quebras_viram_rotulos_legiveis():
    base = {"campaign_id": "c1", "date_start": "2026-11-10", "date_stop": "2026-12-09",
            "spend": "11.6", "impressions": "863", "inline_link_clicks": "6",
            "results": [{"indicator": "actions:lead", "values": [{"value": "4"}]}]}  # fmt: skip
    idade = conv.converter_segmento({**base, "age": "18-24", "gender": "female"}, "idade_genero")
    assert (idade.valor, idade.resultados, idade.gasto) == ("18-24 · mulheres", 4, Decimal("11.6"))
    pos = conv.converter_segmento(
        {**base, "publisher_platform": "instagram", "platform_position": "reels"}, "posicionamento"
    )
    assert pos.valor == "instagram · reels" and pos.inicio == date(2026, 11, 10)
    hora = conv.converter_segmento(
        {**base, "hourly_stats_aggregated_by_advertiser_time_zone": "14:00:00 - 14:59:59"},
        "horario",
    )
    assert hora.valor == "14h"
    sem = conv.converter_segmento({**base, "results": None, "region": "ES"}, "regiao")
    assert sem.resultados is None and sem.indicador is None


def test_relevancia_e_problemas_de_entrega():
    r = conv.converter_relevancia({
        "ad_id": "1", "date_start": "2026-12-03", "date_stop": "2026-12-09", "impressions": "6120",
        "quality_ranking": "ABOVE_AVERAGE", "engagement_rate_ranking": "BELOW_AVERAGE_35",
        "conversion_rate_ranking": "ABOVE_AVERAGE",
    })  # fmt: skip
    assert (r.qualidade, r.engajamento, r.impressoes) == ("ABOVE_AVERAGE", "BELOW_AVERAGE_35", 6120)
    cj = conv.converter_conjunto({
        "id": "s1", "name": "Conjunto", "optimization_goal": "CONVERSATIONS",
        "learning_stage_info": {"status": "FAIL", "last_sig_edit_ts": 1794942234},
        "issues_info": [{"level": "AD_SET", "error_summary": "Público pequeno",
                         "error_message": "A entrega está limitada"}],
    }, "BRL")  # fmt: skip
    assert cj.detalhes["fase_aprendizado"] == "FAIL"
    assert cj.detalhes["problemas_entrega"][0]["resumo"] == "Público pequeno"
    anuncio = conv.converter_anuncio({"id": "a1", "creative": {"thumbnail_url": "https://t"}})
    assert anuncio.detalhes["miniatura"] == "https://t"
