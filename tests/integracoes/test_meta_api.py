from datetime import date
from decimal import Decimal

import pytest
from grafo_falso import api_falsa, erro

from agente_trafego.integracoes.base import ObjetoRef, PlataformaAnuncios, StatusObjeto, TipoObjeto
from agente_trafego.integracoes.meta.cliente import ErroMeta

CONJUNTO = ObjetoRef(TipoObjeto.CONJUNTO, "222")


def test_meta_cumpre_o_contrato():
    api, _, _ = api_falsa(lambda *a: (200, {}))
    assert isinstance(api, PlataformaAnuncios)


async def test_tenta_de_novo_no_limite_de_chamadas_e_espera():
    respostas = [erro(17, "User request limit reached"), erro(4), (200, {"currency": "BRL"})]
    api, grafo, esperas = api_falsa(lambda *a: respostas.pop(0))
    assert api._moeda("act_1") == "BRL"
    assert len(grafo.chamadas) == 3
    assert esperas == [5, 10]  # espera crescente entre as tentativas


async def test_desiste_depois_do_limite_de_tentativas():
    api, grafo, _ = api_falsa(lambda *a: erro(17), tentativas=3)
    with pytest.raises(ErroMeta) as e:
        api._moeda("act_1")
    assert e.value.codigo == 17 and len(grafo.chamadas) == 3


async def test_erro_permanente_nao_tenta_de_novo():
    api, grafo, _ = api_falsa(lambda *a: erro(100, "campo inválido"))
    with pytest.raises(ErroMeta):
        api._moeda("act_1")
    assert len(grafo.chamadas) == 1


async def test_respeita_tempo_de_recuperacao_informado_no_erro():
    cab = {
        "x-business-use-case-usage": {
            "1": [{"call_count": 100, "estimated_time_to_regain_access": 3}]
        }
    }
    respostas = [(*erro(80004), cab), (200, {"currency": "BRL"})]
    api, _, esperas = api_falsa(lambda *a: respostas.pop(0))
    api._moeda("act_1")
    assert esperas == [180]  # 3 minutos, maior que a espera exponencial


async def test_desacelera_quando_o_uso_passa_de_75_por_cento():
    cab = {"x-ad-account-usage": {"acc_id_util_pct": 85}}
    api, _, esperas = api_falsa(lambda *a: (200, {"currency": "BRL"}, cab))
    api._moeda("act_1")
    assert esperas == []  # a primeira chamada não espera
    api._moeda("act_1")
    assert len(esperas) == 1 and 2 < esperas[0] < 20


async def test_pagina_ate_o_fim():
    def rotas(metodo, caminho, params):
        if params.get("after") == "c2":
            return 200, {"data": [{"id": "3"}]}
        prox = "https://graph.facebook.com/v27.0/act_1/campaigns?after=c2"
        return 200, {"data": [{"id": "1"}, {"id": "2"}], "paging": {"next": prox}}

    api, _, _ = api_falsa(rotas)
    assert [d["id"] for d in api._paginar(("act_1", "campaigns"), {})] == ["1", "2", "3"]


async def test_metricas_longas_usam_relatorio_assincrono():
    status = iter(["Job Running", "Job Completed"])

    def rotas(metodo, caminho, params):
        if metodo == "POST" and caminho == "act_1/insights":
            assert params["level"] == "ad" and params["time_increment"] == "1"
            return 200, {"report_run_id": "rr9"}
        if caminho == "rr9":
            return 200, {"async_status": next(status), "async_percent_completion": 50}
        if caminho == "rr9/insights":
            return 200, {"data": [{"ad_id": "9", "date_start": "2026-11-01", "spend": "10"}]}
        raise AssertionError(caminho)

    api, _, esperas = api_falsa(rotas)
    m = await api.metricas_diarias("1", date(2026, 10, 1), date(2026, 11, 29))
    assert len(m) == 1 and m[0].gasto == Decimal(10)
    assert esperas == [2.0]  # esperou o relatório uma vez


async def test_metricas_curtas_sao_sincronas():
    def rotas(metodo, caminho, params):
        assert metodo == "GET" and caminho == "act_1/insights"
        return 200, {"data": []}

    api, _, _ = api_falsa(rotas)
    assert await api.metricas_diarias("act_1", date(2026, 12, 1), date(2026, 12, 7)) == []


async def test_relatorio_que_falha_vira_erro():
    def rotas(metodo, caminho, params):
        if metodo == "POST":
            return 200, {"report_run_id": "rr9"}
        return 200, {"async_status": "Job Failed"}

    api, _, _ = api_falsa(rotas)
    with pytest.raises(ErroMeta):
        await api.metricas_diarias("1", date(2026, 9, 1), date(2026, 11, 29))


async def test_pixel_sem_acesso_nao_derruba_a_coleta():
    def rotas(metodo, caminho, params):
        if caminho == "act_1/adspixels":
            return 200, {"data": [{"id": "px1"}, {"id": "px2"}]}
        if caminho == "px1/stats":
            return erro(10, "sem permissão", status=403)
        return 200, {"data": [{"start_time": "2026-12-01T00:00:00+0000",
                               "data": [{"value": "Lead", "count": 1}]}]}  # fmt: skip

    api, _, _ = api_falsa(rotas)
    sinais = await api.sinais_rastreamento("1", date(2026, 12, 1), date(2026, 12, 1))
    assert {s.pixel_id for s in sinais} == {"px2"}


# --- escritas: só com respostas gravadas, nunca numa conta real ---


async def test_alterar_orcamento_usa_o_campo_que_o_objeto_ja_tem_em_centavos():
    def rotas(metodo, caminho, params):
        if metodo == "GET" and caminho == "222":
            return 200, {"daily_budget": "5000", "account_id": "1", "id": "222"}
        if caminho == "act_1":
            return 200, {"currency": "BRL"}
        assert metodo == "POST" and caminho == "222"
        return 200, {"success": True}

    api, grafo, _ = api_falsa(rotas)
    r = await api.alterar_orcamento(CONJUNTO, Decimal("62.50"))
    assert r == {"campo": "daily_budget", "antes": "50.00", "depois": "62.50", "moeda": "BRL"}
    assert grafo.chamadas[-1] == ("POST", "222", {"daily_budget": "6250"})


async def test_alterar_orcamento_recusa_anuncio_valor_invalido_e_objeto_sem_orcamento():
    api, grafo, _ = api_falsa(lambda m, c, p: (200, {"account_id": "1", "currency": "BRL"}))
    with pytest.raises(ErroMeta):
        await api.alterar_orcamento(ObjetoRef(TipoObjeto.ANUNCIO, "9"), Decimal(10))
    with pytest.raises(ErroMeta):
        await api.alterar_orcamento(CONJUNTO, Decimal(0))
    with pytest.raises(ErroMeta, match="não tem orçamento próprio"):
        await api.alterar_orcamento(CONJUNTO, Decimal(10))
    assert all(m == "GET" for m, _, _ in grafo.chamadas)  # nada foi escrito


async def test_alterar_status():
    def rotas(metodo, caminho, params):
        return 200, ({"status": "ACTIVE"} if metodo == "GET" else {"success": True})

    api, grafo, _ = api_falsa(rotas)
    r = await api.alterar_status(CONJUNTO, StatusObjeto.PAUSADO)
    assert r == {"antes": "ACTIVE", "depois": "PAUSED"}
    assert grafo.chamadas[-1] == ("POST", "222", {"status": "PAUSED"})


async def test_subir_criativo_fica_para_a_etapa_16():
    api, _, _ = api_falsa(lambda *a: (200, {}))
    with pytest.raises(NotImplementedError):
        await api.subir_criativo("1", None, None)


async def test_metricas_ignoram_dia_sem_entrega():
    def rotas(metodo, caminho, params):
        return 200, {"data": [
            {"ad_id": "1", "date_start": "2026-12-01", "spend": "0", "impressions": "0",
             "results": [{"indicator": "actions:lead"}]},
            {"ad_id": "2", "date_start": "2026-12-01", "spend": "0", "impressions": "12"},
        ]}  # fmt: skip

    api, _, _ = api_falsa(rotas)
    m = await api.metricas_diarias("act_1", date(2026, 12, 1), date(2026, 12, 7))
    assert [x.anuncio_externo_id for x in m] == ["2"]
