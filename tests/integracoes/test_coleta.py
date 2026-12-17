from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from agente_trafego.db import contas as repo_contas
from agente_trafego.db.models import (
    AlteracaoConta,
    CriativoAnuncio,
    MetricaDiaria,
    MetricaSegmentada,
    ObjetoAnuncio,
    Organizacao,
    SinalRastreamento,
)
from agente_trafego.integracoes import base
from agente_trafego.integracoes.coleta import coletar_conta
from agente_trafego.integracoes.meta.cliente import ContaMeta

HOJE = date(2026, 12, 10)
T = base.TipoObjeto


class PlataformaFalsa:
    """Implementa `PlataformaAnuncios` em memória, para testar a coleta e o banco."""

    def __init__(self, gasto=Decimal("10.00")):
        self.gasto = gasto
        self.janelas: list[tuple[date, date]] = []
        self.objetos = [
            base.ObjetoAnuncioDados(
                T.CAMPANHA,
                "c1",
                None,
                "Campanha",
                "active",
                Decimal(100),
                {"objetivo": "OUTCOME_LEADS"},
            ),
            base.ObjetoAnuncioDados(T.CONJUNTO, "s1", "c1", "Conjunto", "active"),
            base.ObjetoAnuncioDados(
                T.ANUNCIO, "a1", "s1", "Anúncio", "active", detalhes={"url_destino": "https://x"}
            ),
        ]

    async def listar_contas(self):
        return []

    async def estrutura(self, conta_id):
        criativo = base.CriativoDados(
            "a1", "cr1", "Texto", "Título", None, "LEARN_MORE", "imagem", "https://img"
        )
        return base.EstruturaConta(objetos=self.objetos, criativos=[criativo])

    async def metricas_diarias(self, conta_id, inicio, fim):
        self.janelas.append((inicio, fim))
        dias = [inicio + timedelta(days=i) for i in range((fim - inicio).days + 1)]
        linhas = [self._metrica("a1", d) for d in dias]
        # Um anúncio apagado que só aparece nas métricas.
        linhas.append(
            replace(
                self._metrica("a_apagado", fim),
                conjunto_externo_id="s_apagado",
                nomes={"anuncio": "Antigo", "conjunto": "Conj antigo", "campanha": "Camp"},
            )
        )
        return linhas

    def _metrica(self, anuncio, dia):
        return base.MetricaDiaria(
            anuncio_externo_id=anuncio,
            data=dia,
            gasto=self.gasto,
            impressoes=100,
            alcance=80,
            cliques=5,
            cliques_link=4,
            conversoes=Decimal(1),
            receita=Decimal(0),
            acoes={"conversao_principal": "lead", "acoes": {"lead": "1"}},
            conjunto_externo_id="s1",
            campanha_externo_id="c1",
        )

    async def quebras(self, conta_id, inicio, fim):
        self.janela_quebras = (inicio, fim)
        return [
            base.MetricaSegmentada("c1", "posicionamento", "instagram · reels", inicio, fim,
                                   self.gasto, 1000, 10, Decimal(3), "actions:lead"),
            base.MetricaSegmentada("c1", "posicionamento", "facebook · feed", inicio, fim,
                                   self.gasto, 500, 5, None, None),
        ]  # fmt: skip

    async def relevancia_anuncios(self, conta_id, inicio, fim):
        return [base.RelevanciaAnuncio("a1", inicio, fim, "AVERAGE", "BELOW_AVERAGE_35",
                                       "ABOVE_AVERAGE", 1000)]  # fmt: skip

    async def sinais_rastreamento(self, conta_id, inicio, fim):
        return [base.SinalRastreamento(fim, "px1", "Lead", "todas", 7)]

    async def historico_alteracoes(self, conta_id, inicio, fim):
        quando = datetime(2026, 12, 1, 10, tzinfo=UTC)
        return [
            base.AlteracaoConta(
                "h1", "Fulano", "update_ad_set_budget", {"app_nome": "Power Editor"}, quando
            )
        ]

    async def ler_objeto(self, ref):
        return {}

    async def alterar_orcamento(self, ref, novo_valor):
        raise AssertionError("a coleta nunca escreve")

    async def alterar_status(self, ref, status):
        raise AssertionError("a coleta nunca escreve")

    async def subir_criativo(self, conta_id, midia, spec):
        raise AssertionError("a coleta nunca escreve")


async def criar_conta(session, nome="Org", externo="111"):
    org = Organizacao(nome=nome)
    session.add(org)
    await session.flush()
    conta = ContaMeta(
        f"act_{externo}", externo, "Conta", "ativa", "BRL", "America/Sao_Paulo", None, None, "ativa"
    )
    [c] = await repo_contas.gravar_contas_meta(session, organizacao_id=org.id, contas=[conta])
    return c


async def contar(session, modelo):
    return await session.scalar(select(func.count()).select_from(modelo))


async def test_coleta_grava_tudo_com_hierarquia_e_90_dias(session):
    conta = await criar_conta(session)
    plat = PlataformaFalsa()
    r = await coletar_conta(session, conta, plat, hoje=HOJE)

    assert (r.inicio, r.fim) == (date(2026, 9, 11), date(2026, 12, 9))
    assert plat.janelas == [
        (date(2026, 9, 11), date(2026, 10, 10)),
        (date(2026, 10, 11), date(2026, 11, 9)),
        (date(2026, 11, 10), date(2026, 12, 9)),
    ]
    assert r.objetos == {"campanha": 1, "conjunto": 1, "anuncio": 1}
    assert r.metricas == 93 and r.sinais == 1 and r.alteracoes_novas == 1 and r.criativos == 1
    assert plat.janela_quebras == (date(2026, 11, 10), date(2026, 12, 9))  # 30 dias
    assert r.quebras == 2 and r.relevancia == 1

    objetos = {o.externo_id: o for o in await session.scalars(select(ObjetoAnuncio))}
    assert objetos["a1"].pai_id == objetos["s1"].id and objetos["s1"].pai_id == objetos["c1"].id
    assert objetos["c1"].detalhes == {"objetivo": "OUTCOME_LEADS"}
    assert objetos["a1"].detalhes["url_destino"] == "https://x"
    assert objetos["a1"].detalhes["relevancia"]["engajamento"] == "BELOW_AVERAGE_35"
    # O anúncio apagado entra com a hierarquia, marcado como removido.
    assert objetos["a_apagado"].status == "removido"
    assert objetos["a_apagado"].pai_id == objetos["s_apagado"].id
    assert objetos["s_apagado"].pai_id == objetos["c1"].id
    criativo = await session.scalar(select(CriativoAnuncio))
    assert criativo.objeto_id == objetos["a1"].id and criativo.texto_principal == "Texto"
    assert all(o.organizacao_id == conta.organizacao_id for o in objetos.values())


async def test_rodar_duas_vezes_atualiza_sem_duplicar(session):
    conta = await criar_conta(session)
    await coletar_conta(session, conta, PlataformaFalsa(), hoje=HOJE)
    antes = [
        await contar(session, m)
        for m in (
            ObjetoAnuncio,
            MetricaDiaria,
            CriativoAnuncio,
            SinalRastreamento,
            AlteracaoConta,
            MetricaSegmentada,
        )
    ]

    plat = PlataformaFalsa(gasto=Decimal("12.34"))
    plat.objetos[0] = replace(plat.objetos[0], nome="Campanha renomeada", status="paused")
    r = await coletar_conta(session, conta, plat, hoje=HOJE)

    depois = [
        await contar(session, m)
        for m in (
            ObjetoAnuncio,
            MetricaDiaria,
            CriativoAnuncio,
            SinalRastreamento,
            AlteracaoConta,
            MetricaSegmentada,
        )
    ]
    assert antes == depois
    assert r.alteracoes_novas == 0
    campanha = await session.scalar(select(ObjetoAnuncio).where(ObjetoAnuncio.externo_id == "c1"))
    await session.refresh(campanha)
    assert (campanha.nome, campanha.status) == ("Campanha renomeada", "paused")
    gastos = set(await session.scalars(select(MetricaDiaria.gasto)))
    assert gastos == {Decimal("12.34")}  # métricas regravadas com o valor novo


async def test_mesma_conta_externa_em_duas_organizacoes_fica_separada(session):
    a = await criar_conta(session, "A", "555")
    b = await criar_conta(session, "B", "555")
    await coletar_conta(session, a, PlataformaFalsa(), hoje=HOJE, dias=7)
    await coletar_conta(session, b, PlataformaFalsa(), hoje=HOJE, dias=7)
    por_org = dict(
        (
            await session.execute(
                select(ObjetoAnuncio.organizacao_id, func.count()).group_by(
                    ObjetoAnuncio.organizacao_id
                )
            )
        ).all()
    )
    assert por_org == {a.organizacao_id: 5, b.organizacao_id: 5}


async def test_banco_recusa_ligar_objeto_a_conta_de_outra_organizacao(session):
    a = await criar_conta(session, "A", "1")
    b = await criar_conta(session, "B", "2")
    session.add(
        ObjetoAnuncio(
            organizacao_id=a.organizacao_id,
            conta_id=b.id,
            tipo="campanha",
            externo_id="x",
            nome="x",
            status="active",
        )
    )
    with pytest.raises(IntegrityError):
        await session.flush()


class PlataformaComSaude(PlataformaFalsa):
    def __init__(self, falha=False):
        super().__init__()
        self.falha = falha

    async def saude_conta(self, conta_id):
        if self.falha:
            raise RuntimeError("Meta fora do ar")
        return {"pre_paga": True, "saldo": "120.00", "limite": None, "gasto_no_limite": "0",
                "motivo_desativacao": None, "lida_em": "2026-12-10T09:00:00+00:00"}  # fmt: skip


async def test_coleta_grava_a_saude_da_conta(session):
    conta = await criar_conta(session)
    await coletar_conta(session, conta, PlataformaComSaude(), hoje=HOJE)
    assert conta.saude["pre_paga"] is True and conta.saude["saldo"] == "120.00"


async def test_falha_ao_ler_a_saude_nao_derruba_a_coleta(session):
    conta = await criar_conta(session)
    r = await coletar_conta(session, conta, PlataformaComSaude(falha=True), hoje=HOJE)
    assert r.metricas > 0 and conta.saude is None


async def test_copiloto_le_saude_e_reprovacoes(session):
    from agente_trafego.grafos.comando.contexto_conta import saude_e_reprovacoes

    conta = await criar_conta(session)
    await coletar_conta(session, conta, PlataformaFalsa(), hoje=HOJE)
    conta.saude = {"pre_paga": True, "saldo": "30.00", "limite": "500.00",
                   "gasto_no_limite": "480.00", "motivo_desativacao": None,
                   "lida_em": "2026-12-10T09:00:00+00:00"}  # fmt: skip
    ad = await session.scalar(select(ObjetoAnuncio).where(ObjetoAnuncio.externo_id == "a1"))
    ad.status = "disapproved"
    ad.detalhes = {**ad.detalhes, "motivo_reprovacao": [
        {"categoria": "Saúde e bem-estar", "texto": "Parece que seu anúncio..."}]}  # fmt: skip
    await session.flush()
    texto = await saude_e_reprovacoes(session, conta, datetime(2026, 12, 10, 12, tzinfo=UTC))
    assert "conta pré-paga: saldo de R$ 30,00" in texto and "dá para uns 2,6 dias" in texto
    assert "R$ 480,00 de R$ 500,00 (96" in texto
    assert 'REPROVADO "Anúncio": categoria Saúde e bem-estar' in texto
    assert "promessa de resultado" in texto and "Nunca sugira" in texto
