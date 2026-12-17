# ruff: noqa: F811
"""Relatório diário: números de ontem por objetivo, pergunta do objetivo, ligar e desligar
pelo WhatsApp, envio junto com o resumo da manhã e seguidores lidos na coleta."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from llm_falso import FakeLLM
from sqlalchemy import select
from test_criativo import ag, cifrador, pronto  # noqa: F401
from test_resumo import WhatsAppResumo, _entrada, com_telefone  # noqa: F401

from agente_trafego.db.models import RelatorioDiario
from agente_trafego.decisao.tipos import LinhaDia
from agente_trafego.grafos.entrada.grafo import Contexto, processar
from agente_trafego.integracoes.coleta import _gravar_seguidores
from agente_trafego.resumo import envio, relatorio

AGORA = datetime(2026, 12, 10, 11, 10, tzinfo=UTC)  # 8h10 em Brasília
HOJE = date(2026, 12, 10)
CONVERSA = relatorio.CONVERSA


def _linha(dia: date, gasto, conversas=0, visitas=0, conv=0, receita=0) -> LinhaDia:
    acoes = {CONVERSA: Decimal(conversas)} if conversas else {}
    if visitas:
        acoes["profile_visit_view"] = Decimal(visitas)
    return LinhaDia("a1", "s1", "c1", dia, gasto=Decimal(gasto), conversoes=Decimal(conv),
                    receita=Decimal(receita), cliques_link=40, acoes=acoes)  # fmt: skip


def _dados(linhas, evento=None):
    return SimpleNamespace(hoje=HOJE, dias=tuple(linhas), evento_conversao=evento)


def _conta(objetivo, seguidores=None):
    return SimpleNamespace(nome="Clínica Exemplo", objetivo=objetivo, seguidores=seguidores)


def test_objetivo_do_texto():
    assert relatorio.objetivo_do_texto("conversa no whats") == "conversas"
    assert relatorio.objetivo_do_texto("vendas pelo WhatsApp") == "conversas"
    assert relatorio.objetivo_do_texto("Cadastros") == "cadastros"
    assert relatorio.objetivo_do_texto("venda no site") == "vendas"
    assert relatorio.objetivo_do_texto("ganhar seguidores") == "perfil"
    assert relatorio.objetivo_do_texto("tráfego") == "trafego"
    assert relatorio.objetivo_do_texto("sei lá") is None


def test_relatorio_de_conversas_compara_com_a_semana_e_traz_seguidores():
    ontem = HOJE - timedelta(days=1)
    semana = [_linha(ontem - timedelta(days=i), 100, conversas=10) for i in range(1, 8)]
    seguidores = {"data": HOJE.isoformat(), "total": 1041,
                  "anterior": {"data": ontem.isoformat(), "total": 1000}}  # fmt: skip
    t = relatorio.texto(_conta("conversas", seguidores),
                        _dados([*semana, _linha(ontem, 80, conversas=10, visitas=318)]))  # fmt: skip
    assert t.splitlines() == [
        "Relatório de ontem, 09/12, Clínica Exemplo:",
        "Investimento: R$ 80,00",
        "Conversas iniciadas: 10",
        "Custo por conversa: R$ 8,00 (20% abaixo da média dos 7 dias anteriores)",
        "Visitas ao perfil do Instagram: 318",
        "Seguidores novos: 41",
    ]
    assert "—" not in t and "-" not in t.replace("09/12", "")


def test_relatorio_de_vendas_e_dia_sem_investimento():
    ontem = HOJE - timedelta(days=1)
    t = relatorio.texto(_conta("vendas"), _dados([_linha(ontem, 200, conv=4, receita=1000)]))
    assert "Vendas: 4" in t and "Custo por venda: R$ 50,00" in t
    assert "Faturamento: R$ 1.000,00" in t and "(ROAS): 5,00" in t
    vazio = relatorio.texto(_conta("vendas"), _dados([_linha(ontem - timedelta(days=1), 50)]))
    assert vazio.endswith("A conta não teve investimento ontem.")


def test_palpite_segue_onde_esta_o_investimento():
    ontem = HOJE - timedelta(days=1)
    linhas = [_linha(ontem, 10, conversas=2), _linha(ontem - timedelta(days=1), 90, visitas=50)]
    assert relatorio.sugerir(_dados(linhas)) == "perfil"
    assert relatorio.sugerir(_dados(linhas, evento="purchase")) == "vendas"


def test_seguidores_sem_leitura_de_ontem_nao_aparece():
    conta = _conta("conversas", {"data": HOJE.isoformat(), "total": 10, "anterior": None})
    assert relatorio.seguidores_novos(conta, HOJE) is None


async def test_coleta_guarda_seguidores_de_hoje_e_de_ontem():
    class Plataforma:
        def __init__(self, total):
            self.total = total

        async def seguidores(self, conta_id):
            return {"perfil": "ig1", "usuario": "clinica", "total": self.total}

    conta = SimpleNamespace(conta_externa_id="1", seguidores=None)
    await _gravar_seguidores(conta, Plataforma(1000), HOJE - timedelta(days=1))
    await _gravar_seguidores(conta, Plataforma(1041), HOJE)
    await _gravar_seguidores(conta, Plataforma(1042), HOJE)  # rodar de novo no dia não perde ontem
    assert conta.seguidores["total"] == 1042
    assert conta.seguidores["anterior"] == {"data": (HOJE - timedelta(days=1)).isoformat(),
                                            "total": 1000}  # fmt: skip


async def test_vem_todo_dia_sem_pedir_e_o_gestor_pode_desligar(session, pronto, cifrador):
    ag, fake = pronto
    ctx = Contexto(llm=FakeLLM(), cifrador=cifrador, fabrica=fake)
    dia = AGORA

    # dentro da janela: o relatório vem depois do resumo, uma mensagem por conta, sem pedir
    await _entrada(session, ag.gestor, dia - timedelta(hours=3))
    wa = WhatsAppResumo()
    await envio.enviar_resumos(session, wa, dia)
    textos = [m[1] for m in wa.enviadas]
    assert textos[-1].startswith(f"Relatório de ontem, 09/12, {ag.conta.nome}:")
    await envio.enviar_resumos(session, wa, dia + timedelta(hours=1))
    assert [m[1] for m in wa.enviadas] == textos  # uma vez por dia

    s = await processar(session, ag.gestor, f"desliga o relatório da {ag.conta.nome}",
                        agora=dia, ctx=ctx)  # fmt: skip
    assert s.textos[0].startswith("Desliguei")
    r = await session.scalar(select(RelatorioDiario))
    assert r.ativo is False
    r.ultimo_envio = None  # outro dia: desligada, a conta não entra
    assert await relatorio.do_dia(session, ag.gestor, dia, dia.date()) == []

    s = await processar(session, ag.gestor, f"liga o relatório da {ag.conta.nome}",
                        agora=dia, ctx=ctx)  # fmt: skip
    assert "volta a chegar todo dia" in s.textos[0]
    r = await session.scalar(select(RelatorioDiario))
    assert r.ativo is True


async def test_objetivo_respondido_muda_os_numeros(session, pronto, cifrador):
    ag, _ = pronto
    pendente = relatorio.pendente_objetivo(ag.conta)
    s = await relatorio.responder_objetivo(session, ag.gestor, pendente, "vendas no site",
                                           [ag.conta], AGORA)  # fmt: skip
    assert ag.conta.objetivo == "vendas" and "relatório que chega todo dia" in s.textos[0]


async def test_fora_da_janela_o_modelo_avisa_e_ver_entrega(session, pronto, cifrador, monkeypatch):
    ag, fake = pronto

    async def montar(session, usuario, agora):
        return [], 1, None

    monkeypatch.setattr(envio, "montar", montar)
    ag.conta.objetivo = "conversas"
    wa = WhatsAppResumo()
    await envio.enviar_resumos(session, wa, AGORA)
    assert wa.enviadas[0][2][1] == "o relatório de ontem está pronto"
    ctx = Contexto(llm=FakeLLM(), cifrador=cifrador, fabrica=fake)
    s = await processar(session, ag.gestor, "resumo:ver", agora=AGORA + timedelta(minutes=5),
                        ctx=ctx)  # fmt: skip
    assert len(s.textos) == 1 and s.textos[0].startswith("Relatório de ontem, 09/12,")


async def test_resposta_longa_nao_vira_objetivo(session, pronto):
    ag, _ = pronto
    saida = await relatorio.responder_objetivo(
        session,
        ag.gestor,
        relatorio.pendente_objetivo(ag.conta),
        "olha o instagram do cliente e me diz o que acha dos últimos posts",
        [ag.conta],
        AGORA,
    )
    assert saida is None and ag.conta.objetivo is None


def test_frase_com_objetivo_so_define_quando_afirma():
    assert relatorio.pede("o objetivo da conta X é vendas no site") == "objetivo"
    assert relatorio.pede("qual o melhor objetivo para vendas?") is None
    assert relatorio.pede("manda o relatório de ontem da conta X") == "agora"
    assert relatorio.pede("liga o resumo") is None


def test_chamada_do_modelo():
    assert envio.chamada_do_modelo(2, 1) == ("2 pontos pedem atenção nas suas contas e o "
                                             "relatório de ontem está pronto")  # fmt: skip
    assert envio.chamada_do_modelo(0, 3) == "os relatórios de ontem de 3 contas estão prontos"
