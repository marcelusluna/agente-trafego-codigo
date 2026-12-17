"""Contexto completo da conta para o copiloto: funil da conversa, alterações, entrega e
tendência, sempre com semanas completas e aviso de pouco dado."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from test_contas import Agencia

from agente_trafego.db import anuncios as repo_anuncios
from agente_trafego.db.models import AlteracaoConta
from agente_trafego.grafos.comando import contexto_conta as cc
from agente_trafego.integracoes import base

AGORA = datetime(2026, 12, 10, 15, tzinfo=UTC)
HOJE = AGORA.date()
T = base.TipoObjeto


def metrica(anuncio, conjunto, campanha, dia, iniciou, tres, gasto="50"):
    acoes = {cc.INICIOU: str(iniciou), cc.RESPONDEU: str(iniciou), cc.TRES: str(tres)}
    return base.MetricaDiaria(
        anuncio_externo_id=anuncio, data=dia, gasto=Decimal(gasto), impressoes=1000,
        alcance=800, cliques=20, cliques_link=10, conversoes=Decimal(0), receita=Decimal(0),
        acoes={"conversao_principal": None, "acoes": acoes, "valores": {}},
        conjunto_externo_id=conjunto, campanha_externo_id=campanha,
    )  # fmt: skip


@pytest.fixture
async def ag(session):
    ag = await Agencia.criar(session, "A", "551190")
    objetos = [
        base.ObjetoAnuncioDados(T.CAMPANHA, "c1", None, "Camisetas", "active"),
        base.ObjetoAnuncioDados(T.CONJUNTO, "s1", "c1", "Aberto", "active", Decimal(50),
                                {"tipo_orcamento": "diario", "evento_otimizacao": "CONVERSATIONS"}),
        base.ObjetoAnuncioDados(T.ANUNCIO, "a1", "s1", "Ad 1", "active"),
        base.ObjetoAnuncioDados(T.CAMPANHA, "c2", None, "Esportes", "active"),
        base.ObjetoAnuncioDados(T.CONJUNTO, "s2", "c2", "Torcedores", "active", Decimal(100),
                                {"tipo_orcamento": "diario", "evento_otimizacao": "CONVERSATIONS"}),
        base.ObjetoAnuncioDados(T.ANUNCIO, "a2", "s2", "Ad 2", "active"),
    ]  # fmt: skip
    await repo_anuncios.gravar_objetos(session, ag.conta, objetos)
    return ag


async def test_funil_mostra_queda_real_de_conversa_qualificada(session, ag):
    ontem = HOJE - timedelta(days=1)
    dias_atual = [ontem - timedelta(days=k) for k in range(7)]
    dias_antes = [ontem - timedelta(days=k) for k in range(7, 14)]
    await repo_anuncios.gravar_metricas(session, ag.conta, [
        *[metrica("a1", "s1", "c1", d, 10, 8) for d in dias_antes],  # 80% com 3+ mensagens
        *[metrica("a1", "s1", "c1", d, 10, 3) for d in dias_atual],  # 30%
        *[metrica("a2", "s2", "c2", d, 1, 1) for d in dias_antes + dias_atual],
    ])  # fmt: skip
    texto = await cc.funil_da_conversa(session, ag.conta, AGORA)
    camisetas = texto.split("CAMPANHA Camisetas")[1].split("CAMPANHA")[0]
    assert "80% → 30%" in camisetas and "mudança real" in camisetas
    esportes = texto.split("CAMPANHA Esportes")[1]
    assert "pouco dado" in esportes and "cabe no acaso" in esportes


async def test_semana_incompleta_nao_vira_queda(session, ag):
    """Coleta atrasada: os períodos terminam no último dia coletado."""
    ultimo = HOJE - timedelta(days=3)
    dias = [ultimo - timedelta(days=k) for k in range(14)]
    await repo_anuncios.gravar_metricas(
        session, ag.conta, [metrica("a1", "s1", "c1", d, 10, 5) for d in dias]
    )
    texto = await cc.funil_da_conversa(session, ag.conta, AGORA)
    assert f"só até {ultimo:%d/%m}" in texto
    assert "conversas iniciadas 70 → 70" in texto  # semana cheia contra semana cheia


async def test_entrega_limitada_e_detectada(session, ag):
    ontem = HOJE - timedelta(days=1)
    await repo_anuncios.gravar_metricas(session, ag.conta, [
        *[metrica("a1", "s1", "c1", ontem - timedelta(days=k), 5, 2, gasto="49") for k in range(7)],
        *[metrica("a2", "s2", "c2", ontem - timedelta(days=k), 5, 2, gasto="40") for k in range(7)],
    ])  # fmt: skip
    texto = await cc.entrega_e_orcamento(session, ag.conta, AGORA)
    aberto = next(linha for linha in texto.splitlines() if "Aberto" in linha)
    torcedores = next(linha for linha in texto.splitlines() if "Torcedores" in linha)
    assert "98% do orçamento" in aberto and "quase todo" in aberto
    assert "40% do orçamento" in torcedores and "entrega limitada" in torcedores


async def test_historico_traduz_orcamento_e_esconde_passos_intermediarios(session, ag):
    def alt(tipo, dados, nome, horas):
        return AlteracaoConta(
            organizacao_id=ag.conta.organizacao_id, conta_id=ag.conta.id,
            externo_id=f"x{horas}", autor="Gestor", tipo=tipo, ocorrida_em=AGORA - timedelta(hours=horas),
            detalhe={"dados": dados, "objeto_nome": nome},
        )  # fmt: skip

    session.add_all([
        alt("update_ad_set_budget", {
            "old_value": {"type": "payment_amount", "old_value": 1000},
            "new_value": {"type": "payment_amount", "new_value": 1500, "additional_value": "Por dia"},
        }, "Aberto", 5),
        alt("update_ad_run_status", {"old_value": "Ativo", "new_value": "Processo pendente"}, "Ad 1", 4),
        alt("update_ad_run_status", {"old_value": "Processo pendente", "new_value": "Inativo"}, "Ad 1", 3),
        alt("ad_account_billing_charge", {}, "Conta", 2),
    ])  # fmt: skip
    await session.flush()
    texto = await cc.historico_de_alteracoes(session, ag.conta, AGORA)
    assert "orçamento do conjunto (Aberto): R$ 10,00 → R$ 15,00 por dia" in texto
    assert "Processo pendente → Inativo" in texto
    assert "Ativo → Processo pendente" not in texto
    assert "billing" not in texto


async def test_tendencia_da_a_faixa_normal(session, ag):
    ontem = HOJE - timedelta(days=1)
    await repo_anuncios.gravar_metricas(
        session, ag.conta,
        [metrica("a1", "s1", "c1", ontem - timedelta(days=k), 10, 5) for k in range(56)],
    )  # fmt: skip
    texto = await cc.tendencia_semanal(session, ag.conta, AGORA)
    assert "RESULTADO: conversas iniciadas" in texto
    assert texto.count("70 · R$ 5,00 · R$ 350,00") == 8
    assert "faixa normal do custo por resultado nessas semanas: R$ 5,00 a R$ 5,00" in texto


def test_teste_de_proporcoes():
    assert cc.mesmo_patamar(8, 10, 9, 10)  # 80% contra 90% com 10 conversas: acaso
    assert not cc.mesmo_patamar(80, 100, 30, 100)  # 80% contra 30% com 100: real


# --- coleta completa: resultado oficial, quebras, vídeo, relevância e criativo ---


def test_custo_comparado_separa_diferenca_real_de_acaso():
    # Resto: 100 resultados com R$ 600 (R$ 6 cada). Segmento com R$ 600:
    assert cc.custo_comparado(600, 95, 600, 100) == 0  # R$ 6,32: acaso
    assert cc.custo_comparado(600, 60, 600, 100) == -1  # R$ 10: mais caro de verdade
    assert cc.custo_comparado(600, 150, 600, 100) == 1  # R$ 4: mais barato de verdade
    assert cc.custo_comparado(600, 3, 0, 0) == 0  # sem base de comparação


def test_nome_do_indicador_em_portugues():
    assert cc.nome_indicador("actions:onsite_conversion.messaging_conversation_started_7d") == (
        "conversas iniciadas"
    )
    assert cc.nome_indicador("profile_visit_view") == "visitas ao perfil"
    assert cc.nome_indicador("actions:offsite_conversion.fb_pixel_purchase") == "compras no site"
    assert cc.nome_indicador(None) == "resultado não informado"


async def test_tendencia_usa_resultado_oficial_do_gerenciador(session, ag):
    """Conta de visita ao perfil: sem o resultado oficial, a tendência não tinha custo."""
    ontem = HOJE - timedelta(days=1)
    linhas = []
    for k in range(28):
        m = metrica("a1", "s1", "c1", ontem - timedelta(days=k), 0, 0, gasto="10")
        acoes = {**m.acoes, "resultado": {"indicador": "profile_visit_view", "valor": "20"}}
        linhas.append(base.MetricaDiaria(**{**m.__dict__, "acoes": acoes}))
    await repo_anuncios.gravar_metricas(session, ag.conta, linhas)
    texto = await cc.tendencia_semanal(session, ag.conta, AGORA, semanas=4)
    assert "RESULTADO: visitas ao perfil" in texto
    assert "140 · R$ 0,50 · R$ 70,00" in texto  # 7 dias x 20 visitas, R$ 70 por semana


async def test_quebras_apontam_segmento_mais_caro(session, ag):
    ini, fim = HOJE - timedelta(days=30), HOJE - timedelta(days=1)

    def seg(valor, gasto, resultados):
        return base.MetricaSegmentada("c1", "idade_genero", valor, ini, fim, Decimal(gasto),
                                      10000, 100, Decimal(resultados), "actions:lead")  # fmt: skip

    await repo_anuncios.gravar_quebras(session, ag.conta, [
        seg("25-34 · mulheres", "600", 150), seg("45-54 · mulheres", "600", 40),
        seg("35-44 · mulheres", "600", 100),
    ])  # fmt: skip
    texto = await cc.quebras_do_resultado(session, ag.conta, "idade_genero")
    assert "45-54 · mulheres" in texto.split("MAIS CARO")[0].splitlines()[-1]
    assert "25-34 · mulheres" in texto.split("MAIS BARATO")[0].splitlines()[-1]
    with pytest.raises(ValueError):
        await cc.quebras_do_resultado(session, ag.conta, "cor_do_cabelo")


async def test_retencao_usa_visualizacao_de_3_segundos(session, ag):
    ontem = HOJE - timedelta(days=1)
    m = metrica("a1", "s1", "c1", ontem, 0, 0)
    acoes = {**m.acoes, "acoes": {**m.acoes["acoes"], "video_view": "250"},
             "video": {"inicio": "950", "p25": "100", "p100": "25", "thruplay": "60"}}  # fmt: skip
    await repo_anuncios.gravar_metricas(
        session, ag.conta, [base.MetricaDiaria(**{**m.__dict__, "acoes": acoes})]
    )
    texto = await cc.retencao_do_video(session, ag.conta, AGORA, 7)
    # 250 de 1.000 impressões assistiram 3s (não os 950 de reprodução automática)
    assert "Ad 1: 1.000 · 25% · 40% ·" in texto
    assert "[pouco dado]" not in texto


async def test_relevancia_agrupa_conjuntos_iguais_e_traduz_notas(session, ag):
    objetos = [
        base.ObjetoAnuncioDados(T.CONJUNTO, "s3", "c1", "Aberto", "active", None,
                                {"fase_aprendizado": "FAIL",
                                 "problemas_entrega": [{"resumo": "Público pequeno"}]}),
        base.ObjetoAnuncioDados(T.CONJUNTO, "s4", "c1", "Aberto", "active", None,
                                {"fase_aprendizado": "FAIL",
                                 "problemas_entrega": [{"resumo": "Público pequeno"}]}),
    ]  # fmt: skip
    await repo_anuncios.gravar_objetos(session, ag.conta, objetos)
    ini, fim = HOJE - timedelta(days=7), HOJE - timedelta(days=1)
    await repo_anuncios.gravar_relevancia(session, ag.conta, [
        base.RelevanciaAnuncio("a1", ini, fim, "BELOW_AVERAGE_20", "AVERAGE", "UNKNOWN", 5000),
    ])  # fmt: skip
    texto = await cc.relevancia_e_aprendizado(session, ag.conta)
    assert "aprendizado limitado" in texto and "(2 conjuntos com esse nome)" in texto
    assert "Ad 1: abaixo da média (entre os 20% piores) · na média · sem nota" in texto


async def test_ver_criativo_manda_imagem_e_so_o_texto_vai_para_a_trava(session, ag, monkeypatch):
    from agente_trafego.grafos.comando import copiloto as cop

    await repo_anuncios.gravar_objetos(session, ag.conta, [
        base.ObjetoAnuncioDados(T.ANUNCIO, "a1", "s1", "Ad 1", "active",
                                detalhes={"miniatura": "https://cdn/img.jpg"}),
    ])  # fmt: skip
    imagem = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                          "data": "AAAA"}}  # fmt: skip
    pedidas = []

    async def baixar(url):
        pedidas.append(url)
        return imagem

    monkeypatch.setattr(cop, "baixar_imagem", baixar)
    c = cop.Copiloto({"session": session, "agora": AGORA, "contas": [ag.conta]})
    saida = await c.executar("ver_criativo", {"conta": "c1", "anuncio": "Ad 1"})
    assert pedidas == ["https://cdn/img.jpg"] and saida[1] == imagem
    assert c.consultado == ["CRIATIVO: Ad 1 (active)"]

    async def falha(url):
        return None

    monkeypatch.setattr(cop, "baixar_imagem", falha)
    texto = await c.executar("ver_criativo", {"conta": "c1", "anuncio": "Ad 1"})
    assert isinstance(texto, str) and "imagem indisponível" in texto
