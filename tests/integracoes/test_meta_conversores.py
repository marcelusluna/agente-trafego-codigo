from datetime import date
from decimal import Decimal

from agente_trafego.integracoes.base import TipoObjeto
from agente_trafego.integracoes.meta import conversores as conv
from agente_trafego.integracoes.meta.limites import UsoMeta, espera_necessaria, ler_uso


def test_centavos_respeitam_moeda():
    assert conv.de_centavos("12345", "BRL") == Decimal("123.45")
    assert conv.de_centavos("500", "JPY") == Decimal("500.00")
    assert conv.de_centavos("0", "BRL") is None
    assert conv.para_centavos(Decimal("80.5"), "BRL") == 8050
    assert conv.para_centavos(Decimal(500), "JPY") == 500


def test_conjunto_guarda_otimizacao_atribuicao_e_publico():
    o = conv.converter_conjunto(
        {
            "id": "2",
            "name": "Conjunto",
            "campaign_id": "1",
            "effective_status": "CAMPAIGN_PAUSED",
            "daily_budget": "5000",
            "optimization_goal": "OFFSITE_CONVERSIONS",
            "attribution_spec": [{"event_type": "CLICK_THROUGH", "window_days": 7}],
            "targeting": {"age_min": 25},
            "learning_stage_info": {"status": "LEARNING"},
            "bid_amount": 150,
        },
        "BRL",
    )
    assert o.tipo == TipoObjeto.CONJUNTO and o.pai_externo_id == "1"
    assert o.status == "campaign_paused" and o.orcamento == Decimal("50.00")
    assert o.detalhes["tipo_orcamento"] == "diario"
    assert o.detalhes["evento_otimizacao"] == "OFFSITE_CONVERSIONS"
    assert o.detalhes["janela_atribuicao"][0]["window_days"] == 7
    assert o.detalhes["publico"] == {"age_min": 25}
    assert o.detalhes["fase_aprendizado"] == "LEARNING"
    assert o.detalhes["lance"] == "1.50"


def test_campanha_com_orcamento_vitalicio():
    o = conv.converter_campanha({"id": "1", "lifetime_budget": "100000", "objective": "X"}, "BRL")
    assert o.orcamento == Decimal("1000.00") and o.detalhes["tipo_orcamento"] == "vitalicio"


def test_criativo_de_link_de_video_e_dinamico():
    link = conv.converter_criativo(
        {
            "id": "9",
            "creative": {
                "id": "c1",
                "object_story_spec": {
                    "link_data": {
                        "message": "Texto",
                        "name": "Título",
                        "description": "Desc",
                        "link": "https://site/x",
                        "picture": "https://img",
                        "call_to_action": {"type": "LEARN_MORE"},
                    }
                },
            },
        }
    )
    assert (link.texto_principal, link.titulo, link.descricao) == ("Texto", "Título", "Desc")
    assert link.chamada == "LEARN_MORE" and link.tipo_midia == "imagem"
    assert (
        conv.converter_anuncio(
            {
                "id": "9",
                "creative": {"object_story_spec": {"link_data": {"link": "https://site/x"}}},
            }
        ).detalhes["url_destino"]
        == "https://site/x"
    )

    video = conv.converter_criativo(
        {
            "id": "9",
            "creative": {"video_id": "v1", "body": "Fala", "call_to_action_type": "MESSAGE_PAGE"},
        }
    )
    assert (
        video.tipo_midia == "video" and video.midia_ref == "v1" and video.texto_principal == "Fala"
    )

    feed = conv.converter_criativo(
        {
            "id": "9",
            "creative": {"asset_feed_spec": {"bodies": [{"text": "A"}], "titles": [{"text": "T"}]}},
        }
    )
    assert feed.texto_principal == "A" and feed.titulo == "T"
    assert conv.converter_criativo({"id": "9"}) is None


def test_metrica_escolhe_conversao_principal_sem_somar_duplicadas():
    m = conv.converter_metrica(
        {
            "ad_id": "9",
            "adset_id": "2",
            "campaign_id": "1",
            "date_start": "2026-12-01",
            "spend": "100.50",
            "impressions": "1000",
            "reach": "800",
            "clicks": "50",
            "inline_link_clicks": "40",
            "actions": [
                {"action_type": "landing_page_view", "value": "30"},
                {"action_type": "lead", "value": "4"},
                {"action_type": "offsite_conversion.fb_pixel_lead", "value": "4"},
                {"action_type": "omni_purchase", "value": "2"},
                {"action_type": "offsite_conversion.fb_pixel_purchase", "value": "2"},
            ],
            "action_values": [{"action_type": "omni_purchase", "value": "300.00"}],
        }
    )
    assert m.data == date(2026, 12, 1) and m.gasto == Decimal("100.50")
    assert m.conversoes == Decimal(2) and m.receita == Decimal("300.00")  # compra vem antes de lead
    assert m.acoes["conversao_principal"] == "omni_purchase"
    assert m.acoes["acoes"]["landing_page_view"] == "30"


def test_metrica_de_conversa_e_sem_conversao():
    conversa = conv.converter_metrica(
        {
            "ad_id": "9",
            "date_start": "2026-12-01",
            "actions": [
                {"action_type": "onsite_conversion.messaging_conversation_started_7d", "value": "3"}
            ],
        }
    )
    assert conversa.conversoes == Decimal(3)
    nada = conv.converter_metrica({"ad_id": "9", "date_start": "2026-12-01"})
    assert nada.conversoes == 0 and nada.acoes["conversao_principal"] is None


def test_stats_do_pixel_somam_por_dia():
    horas = [
        {"start_time": "2026-12-01T10:00:00+0000", "data": [{"value": "Lead", "count": 2}]},
        {"start_time": "2026-12-01T11:00:00+0000", "data": [{"value": "Lead", "count": 3}]},
        {"start_time": "2026-12-02T00:00:00+0000", "data": [{"value": "PageView", "count": 7}]},
    ]
    sinais = conv.converter_stats_pixel("px", horas, "event")
    assert [(s.data.day, s.evento, s.origem, s.quantidade) for s in sinais] == [
        (1, "Lead", "todas", 5),
        (2, "PageView", "todas", 7),
    ]
    origem = conv.converter_stats_pixel(
        "px", [{"start_time": "2026-12-01T10:00:00+0000", "data": [{"value": "SERVER", "count": 4}]}],
        "event_source",
    )  # fmt: skip
    assert (origem[0].evento, origem[0].origem) == ("*", "servidor")


def test_atividade_tem_id_estavel_mesmo_com_extra_data_variando():
    base = {
        "event_time": "2026-12-01T10:00:00+0000",
        "event_type": "update_ad_set_budget",
        "object_id": "2",
        "actor_id": "77",
        "actor_name": "Fulano",
        "application_name": "Power Editor",
    }
    a = conv.converter_atividade({**base, "extra_data": '{"old_value": 1, "new_value": 2}'})
    b = conv.converter_atividade({**base, "extra_data": '{"new_value": 2, "old_value": 1}'})
    assert a.externo_id == b.externo_id
    assert a.autor == "Fulano" and a.detalhe["app_nome"] == "Power Editor"
    assert a.detalhe["dados"] == {"old_value": 1, "new_value": 2}
    assert a.ocorrida_em.tzinfo is not None


def test_uso_le_os_tres_cabecalhos_e_define_espera():
    uso = ler_uso(
        {
            "X-App-Usage": '{"call_count": 10, "total_cputime": 5, "total_time": 3}',
            "x-ad-account-usage": '{"acc_id_util_pct": 40, "reset_time_duration": 0}',
            "x-business-use-case-usage": (
                '{"123": [{"type": "ads_insights", "call_count": 82, "total_cputime": 1,'
                ' "total_time": 1, "estimated_time_to_regain_access": 0}]}'
            ),
        }
    )
    assert uso.pct == 82
    assert 2 < espera_necessaria(uso) < 20
    assert espera_necessaria(UsoMeta(pct=50, recuperar_em_s=0)) == 0
    assert espera_necessaria(UsoMeta(pct=100, recuperar_em_s=120)) == 120
    assert espera_necessaria(UsoMeta(pct=100, recuperar_em_s=99999)) == 300
    assert ler_uso({"x-app-usage": "lixo"}).pct == 0


def test_anuncio_guarda_motivo_da_reprovacao_e_problema_de_entrega():
    d = conv.converter_anuncio({
        "id": "9", "effective_status": "DISAPPROVED",
        "ad_review_feedback": {"global": {"Atributos pessoais": "Texto da Meta"}},
        "issues_info": [{"error_summary": "Mídia arquivada", "error_message": "A mídia..."}],
    }).detalhes  # fmt: skip
    assert d["motivo_reprovacao"] == [{"categoria": "Atributos pessoais", "texto": "Texto da Meta"}]
    assert d["problemas_entrega"] == [{"resumo": "Mídia arquivada", "mensagem": "A mídia..."}]
    assert "motivo_reprovacao" not in conv.converter_anuncio({"id": "8"}).detalhes
