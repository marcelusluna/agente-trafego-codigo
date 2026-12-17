from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from agente_trafego.db import anuncios as repo
from agente_trafego.db import contas as repo_contas
from agente_trafego.db.leitura_decisao import evento_mais_frequente, montar_dados
from agente_trafego.db.models import Organizacao
from agente_trafego.integracoes import base
from agente_trafego.integracoes.meta.cliente import ContaMeta

AGORA = datetime(2026, 12, 10, 15, tzinfo=UTC)
HOJE = date(2026, 12, 10)
T = base.TipoObjeto
CONVERSA = "onsite_conversion.messaging_conversation_started_7d"


async def criar_conta(session):
    org = Organizacao(nome="Org")
    session.add(org)
    await session.flush()
    conta = ContaMeta("act_111", "111", "Conta", "ativa", "BRL", "America/Sao_Paulo", None, None,
                      "ativa")  # fmt: skip
    [c] = await repo_contas.gravar_contas_meta(session, organizacao_id=org.id, contas=[conta])
    return c


def metrica(anuncio, dia, conversas=0, leads=0, gasto="10"):
    acoes = {}
    if conversas:
        acoes[CONVERSA] = str(conversas)
    if leads:
        acoes["lead"] = str(leads)
    return base.MetricaDiaria(
        anuncio_externo_id=anuncio, data=dia, gasto=Decimal(gasto), impressoes=1000, alcance=800,
        cliques=20, cliques_link=15, conversoes=Decimal(0), receita=Decimal(0),
        acoes={"conversao_principal": None, "acoes": acoes, "valores": {}},
        conjunto_externo_id="s1", campanha_externo_id="c1",
    )  # fmt: skip


def alteracao(id_, tipo, objeto, quando, antes=None):
    dados = {"old_value": {"old_value": antes}} if antes is not None else {}
    return base.AlteracaoConta(id_, "Fulano", tipo,
                               {"objeto_id": objeto, "app_nome": "Power Editor", "dados": dados},
                               quando)  # fmt: skip


async def test_monta_dados_do_banco(session):
    conta = await criar_conta(session)
    objetos = [
        base.ObjetoAnuncioDados(T.CAMPANHA, "c1", None, "Campanha", "active",
                                detalhes={"objetivo": "OUTCOME_LEADS"}),
        base.ObjetoAnuncioDados(T.CONJUNTO, "s1", "c1", "Conjunto", "active", Decimal(30),
                                {"evento_otimizacao": "OFFSITE_CONVERSIONS",
                                 "objeto_promovido": {"custom_event_type": "LEAD"}}),
        base.ObjetoAnuncioDados(T.CONJUNTO, "s2", "c1", "Antigo", "archived", Decimal(10)),
        base.ObjetoAnuncioDados(T.CONJUNTO, "s3", "c1", "Estável", "active", Decimal(10)),
        base.ObjetoAnuncioDados(T.ANUNCIO, "a1", "s1", "Anúncio", "active",
                                detalhes={"url_destino": "https://x"}),
    ]  # fmt: skip
    mapa = await repo.gravar_objetos(session, conta, objetos)
    assert mapa
    dias = [HOJE - timedelta(days=k) for k in range(1, 21)]
    await repo.gravar_metricas(
        session, conta, [metrica("a1", d, conversas=3, leads=1) for d in dias]
    )
    await repo.gravar_alteracoes(session, conta, [
        alteracao("h1", "update_ad_set_budget", "s1", AGORA - timedelta(hours=5), antes=2500),
        alteracao("h2", "update_ad_set_budget", "s1", AGORA - timedelta(days=4), antes=2000),
        alteracao("h3", "create_ad_set", "s1", AGORA - timedelta(days=3)),
    ])  # fmt: skip
    await repo.gravar_sinais(
        session, conta, [base.SinalRastreamento(dias[0], "px", "Lead", "todas", 5)]
    )

    d, inferido = await montar_dados(session, conta, agora=AGORA)
    assert inferido and d.evento_conversao == CONVERSA
    assert sum(linha.conversoes for linha in d.dias) == 60
    s1 = d.objeto("s1")
    assert s1.orcamento == Decimal(30) and s1.orcamento_24h_atras == Decimal(25)
    assert s1.ultimo_ajuste == AGORA - timedelta(hours=5)
    assert s1.em_aprendizado  # criado há 3 dias, 9 conversões desde então (< 50)
    assert d.objeto("c1").em_aprendizado and d.objeto("a1").em_aprendizado
    assert s1.evento_pixel_otimizado == "LEAD" and s1.objetivo == "OUTCOME_LEADS"
    assert d.objeto("s2").arquivado and not d.objeto("s2").ativo
    assert d.objeto("a1").url_destino == "https://x"
    assert d.estado.ativa and d.estado.gasto_mes == Decimal(90)  # 1 a 9 de dezembro
    assert d.estado.dias_restantes_mes == 22
    assert len(d.alteracoes) == 3 and len(d.sinais) == 1

    d2, inferido2 = await montar_dados(session, conta, evento_conversao="lead", agora=AGORA)
    assert not inferido2 and sum(linha.conversoes for linha in d2.dias) == 20
    assert d2.objeto("s1").em_aprendizado  # orçamento mexido hoje: volta a aprender
    assert not d2.objeto("s3").em_aprendizado  # nenhuma mudança recente


def test_evento_mais_frequente_desempata_pela_prioridade():
    class M:
        def __init__(self, acoes):
            self.acoes = {"acoes": acoes}

    assert evento_mais_frequente([]) is None
    assert evento_mais_frequente([M({"lead": "2", "omni_purchase": "2"})]) == "omni_purchase"
    assert evento_mais_frequente([M({"lead": "5", "link_click": "90"})]) == "lead"
