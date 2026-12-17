"""Time da agência: convite pelo WhatsApp, aceite, recusa e o resumo semanal do dono.
Banco de verdade; Meta e WhatsApp falsos."""

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from llm_falso import FakeLLM
from sqlalchemy import select
from test_contas import meta
from test_criativo import metrica
from test_meta_conexao import FakeMeta

from agente_trafego import equipe
from agente_trafego.db import anuncios as repo_anuncios
from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.models import (
    ContaAnuncio,
    ConviteTime,
    DirecaoMensagem,
    FatoCliente,
    MensagemWhatsApp,
    Organizacao,
    Papel,
    ResumoDiario,
    ResumoSemanal,
    StatusOrganizacao,
    StatusUsuario,
    TipoFato,
    Usuario,
)
from agente_trafego.grafos.entrada.grafo import Contexto, processar
from agente_trafego.integracoes import base
from agente_trafego.integracoes.base import TipoObjeto as T
from agente_trafego.integracoes.meta.conexao import conectar_meta
from agente_trafego.onboarding import criar_espaco
from agente_trafego.resumo import semanal
from agente_trafego.seguranca.cripto import CifradorLocal

AGORA = datetime(2026, 12, 14, 11, 20, tzinfo=UTC)  # segunda, 8h20 em Brasília
DONO_TEL = "5511900000001"
GESTOR_TEL = "5511900000002"


class WhatsAppFalso:
    def __init__(self):
        self.enviadas = []

    async def enviar_texto(self, para, texto, phone_number_id=None):
        self.enviadas.append((para, "texto", texto, None))
        return [f"w{len(self.enviadas)}"]

    async def enviar_botoes(self, para, texto, botoes, phone_number_id=None):
        self.enviadas.append((para, "botoes", texto, botoes))
        return [f"w{len(self.enviadas)}"]

    async def enviar_modelo(self, para, nome, corpo, botao_url=None, botao_resposta=None,
                            idioma="pt_BR", phone_number_id=None):  # fmt: skip
        self.enviadas.append((para, "modelo", nome, botao_resposta))
        return [f"w{len(self.enviadas)}"]


@pytest.fixture
def cifrador():
    return CifradorLocal(os.urandom(32))


@pytest.fixture
def wa():
    return WhatsAppFalso()


@pytest.fixture
def fake():
    return FakeMeta(contas=[meta("7001", nome="Clínica Compartilhada"),
                            meta("7002", nome="Loja Só Dele")])  # fmt: skip


def _ctx(wa, cifrador, fake):
    return Contexto(llm=FakeLLM(), whatsapp=wa, cifrador=cifrador, fabrica=fake)


async def _entrada(session, u, quando, texto="oi"):
    session.add(MensagemWhatsApp(organizacao_id=u.organizacao_id, usuario_id=u.id,
                                 wa_message_id=f"in{u.id}{quando.timestamp()}",
                                 direcao=DirecaoMensagem.ENTRADA, tipo="text", conteudo=texto,
                                 criado_em=quando))  # fmt: skip
    await session.flush()


@pytest.fixture
async def agencia(session, cifrador):
    """O dono conectou o Facebook dele e enxerga a conta compartilhada."""
    org = Organizacao(nome="Agência Teste")
    session.add(org)
    await session.flush()
    dono = Usuario(organizacao_id=org.id, nome="Pedro Dono", papel=Papel.ADMIN,
                   telefone_whatsapp=DONO_TEL)  # fmt: skip
    session.add(dono)
    await session.flush()
    await conectar_meta(session, usuario=dono, token="EAAdono", cifrador=cifrador,
                        fabrica_meta=FakeMeta(contas=[meta("7001", nome="Clínica Compartilhada")]))  # fmt: skip
    await _entrada(session, dono, AGORA - timedelta(hours=1))
    return org, dono


@pytest.fixture
async def gestor(session, cifrador, fake):
    """Gestor que usava a IA sozinho, com o que ensinou e a verba de uma conta."""
    gestor, org = await criar_espaco(session, GESTOR_TEL, "Ana Gestora")
    await conectar_meta(session, usuario=gestor, token="EAAana", cifrador=cifrador,
                        fabrica_meta=fake)  # fmt: skip
    contas = {c.conta_externa_id: c for c in await session.scalars(
        select(ContaAnuncio).where(ContaAnuncio.organizacao_id == org.id))}  # fmt: skip
    contas["7001"].verba_mensal = Decimal(5000)
    contas["7001"].meta_resultados_mes = 40
    session.add(FatoCliente(organizacao_id=org.id, conta_id=contas["7002"].id,
                            tipo=TipoFato.CONTEXTO, texto="Ticket médio de R$ 400.",
                            criado_por_id=gestor.id, canal="whatsapp"))  # fmt: skip
    await _entrada(session, gestor, AGORA - timedelta(hours=2))
    return gestor


def test_entende_o_pedido_de_convite():
    assert equipe.pedido_de_convite(
        "adiciona a Ana no meu time, o whatsapp dela é 11 90000-0002"
    ) == ("5511900000002", "Ana")
    assert equipe.pedido_de_convite("coloca o Bruno na equipe: +55 (27) 99999-1111") == (
        "5527999991111", "Bruno")  # fmt: skip
    assert equipe.pedido_de_convite("adiciona verba de 500 no conjunto 11 99999") is None
    assert equipe.pedido_de_convite("como está o time de vendas da clínica?") is None


async def test_convite_dentro_da_janela_e_aceite_leva_contas_e_memoria(
    session, agencia, gestor, wa, cifrador, fake
):
    org, dono = agencia
    ctx = _ctx(wa, cifrador, fake)
    saida = await processar(session, dono, "adiciona a Ana no meu time, o whatsapp dela é "
                            "11 90000-0002", agora=AGORA, ctx=ctx)  # fmt: skip
    assert "Mandei o convite" in saida.textos[0]
    para, tipo, texto, botoes = wa.enviadas[-1]
    assert para == GESTOR_TEL and tipo == "botoes" and "Pedro quer te adicionar" in texto
    convite = await session.scalar(select(ConviteTime))
    assert botoes == [(f"time:aceitar:{convite.id}", "Aceitar"),
                      (f"time:recusar:{convite.id}", "Recusar")]  # fmt: skip

    saida = await processar(session, gestor, f"time:aceitar:{convite.id}",
                            agora=AGORA + timedelta(minutes=1), ctx=ctx)  # fmt: skip
    assert "você entrou no time de Pedro" in saida.textos[0]
    assert "2 conta(s) vieram junto" in saida.textos[0]
    for t in saida.textos:
        assert "—" not in t and "---" not in t

    novo = await session.scalar(select(Usuario).where(Usuario.telefone_whatsapp == GESTOR_TEL))
    assert novo.organizacao_id == org.id and novo.papel == Papel.GESTOR
    assert gestor.status == StatusUsuario.INATIVO and gestor.telefone_whatsapp is None
    antiga = await session.get(Organizacao, gestor.organizacao_id)
    assert antiga.status == StatusOrganizacao.CANCELADO

    contas = {c.conta_externa_id: c for c in await session.scalars(
        select(ContaAnuncio).where(ContaAnuncio.organizacao_id == org.id))}  # fmt: skip
    assert set(contas) == {"7001", "7002"}  # a compartilhada não duplicou
    assert contas["7001"].verba_mensal == Decimal(5000)
    assert contas["7001"].meta_resultados_mes == 40
    fatos = (await session.scalars(select(FatoCliente).where(
        FatoCliente.organizacao_id == org.id))).all()  # fmt: skip
    assert [(f.texto, f.conta_id) for f in fatos] == [("Ticket médio de R$ 400.",
                                                       contas["7002"].id)]  # fmt: skip
    # o gestor só vê as do Facebook dele; o dono passa a ver as do time
    assert {c.conta_externa_id for c in await contas_visiveis(session, novo)} == {"7001", "7002"}
    assert {c.conta_externa_id for c in await contas_visiveis(session, dono)} == {"7001", "7002"}
    assert any(p == DONO_TEL and "aceitou e entrou no seu time" in t
               for p, _, t, _ in wa.enviadas)  # fmt: skip
    assert convite.status == "aceito"


async def test_fora_da_janela_vai_o_modelo_e_o_botao_mostra_o_convite(
    session, agencia, gestor, wa, cifrador, fake
):
    _, dono = agencia
    ctx = _ctx(wa, cifrador, fake)
    depois = AGORA + timedelta(days=2)  # a última mensagem da Ana foi há mais de 24 horas
    await processar(session, dono, "convida a Ana pro time, 5511900000002", agora=depois,
                    ctx=ctx)  # fmt: skip
    convite = await session.scalar(select(ConviteTime))
    assert wa.enviadas[-1] == (GESTOR_TEL, "modelo", equipe.MODELO, f"time:ver:{convite.id}")
    saida = await processar(session, gestor, f"time:ver:{convite.id}", agora=depois, ctx=ctx)
    assert "Pedro quer te adicionar" in saida.textos[0]
    assert [b.titulo for b in saida.botoes] == ["Aceitar", "Recusar"]


async def test_recusa_mantem_o_espaco_e_avisa_o_dono(session, agencia, gestor, wa, cifrador,
                                                     fake):  # fmt: skip
    _, dono = agencia
    ctx = _ctx(wa, cifrador, fake)
    await processar(session, dono, "adiciona a Ana no time 11900000002", agora=AGORA, ctx=ctx)
    convite = await session.scalar(select(ConviteTime))
    saida = await processar(session, gestor, f"time:recusar:{convite.id}", agora=AGORA, ctx=ctx)
    assert "continua com o seu espaço" in saida.textos[0]
    assert gestor.status == StatusUsuario.ATIVO and gestor.telefone_whatsapp == GESTOR_TEL
    assert convite.status == "recusado"
    assert any(p == DONO_TEL and "recusou" in t for p, _, t, _ in wa.enviadas)
    # o mesmo botão de novo não faz nada
    saida = await processar(session, gestor, f"time:aceitar:{convite.id}", agora=AGORA, ctx=ctx)
    assert "não vale mais" in saida.textos[0]


async def test_so_dono_ou_coordenador_convida_e_convite_vence(session, agencia, gestor, wa,
                                                              cifrador, fake):  # fmt: skip
    _, dono = agencia
    ctx = _ctx(wa, cifrador, fake)
    gestor.papel = Papel.GESTOR
    saida = await processar(session, gestor, "adiciona o Bruno no meu time 11900000009",
                            agora=AGORA, ctx=ctx)  # fmt: skip
    assert "dono da agência ou um coordenador" in saida.textos[0]
    gestor.papel = Papel.ADMIN

    await processar(session, dono, "adiciona a Ana no time 11900000002", agora=AGORA, ctx=ctx)
    convite = await session.scalar(select(ConviteTime))
    saida = await processar(session, gestor, f"time:aceitar:{convite.id}",
                            agora=AGORA + timedelta(days=8), ctx=ctx)  # fmt: skip
    assert "não vale mais" in saida.textos[0]


async def test_convite_de_numero_sem_conversa_aparece_no_primeiro_contato(
    session, agencia, wa, cifrador, fake
):
    _, dono = agencia
    ctx = _ctx(wa, cifrador, fake)
    saida = await processar(session, dono, "adiciona o Bruno no time 11900000003", agora=AGORA,
                            ctx=ctx)  # fmt: skip
    assert "Mandei o convite" in saida.textos[0]  # foi a mensagem modelo
    assert wa.enviadas[-1][1] == "modelo"
    bruno, _ = await criar_espaco(session, "5511900000003", "Bruno")
    saida = await processar(session, bruno, "oi", agora=AGORA + timedelta(minutes=5), ctx=ctx)
    assert "Pedro quer te adicionar" in saida.textos[0]
    assert [b.titulo for b in saida.botoes] == ["Aceitar", "Recusar"]


# --- resumo semanal ---


async def _com_numeros(session, conta, cpa_antes, cpa_agora):
    hoje = AGORA.date()
    await repo_anuncios.gravar_objetos(session, conta, [
        base.ObjetoAnuncioDados(T.CAMPANHA, f"c{conta.id}", None, "Campanha", "active"),
        base.ObjetoAnuncioDados(T.CONJUNTO, f"s{conta.id}", f"c{conta.id}", "Conjunto", "active",
                                Decimal(100)),
        base.ObjetoAnuncioDados(T.ANUNCIO, f"a{conta.id}", f"s{conta.id}", "Anúncio", "active"),
    ])  # fmt: skip
    linhas = []
    for k in range(1, 15):
        cpa = cpa_agora if k <= 7 else cpa_antes
        linhas.append(metrica(f"a{conta.id}", f"s{conta.id}", hoje - timedelta(days=k),
                              100 // cpa, "100"))  # fmt: skip
    await repo_anuncios.gravar_metricas(session, conta, linhas)


async def test_resumo_semanal_do_dono(session, agencia, gestor, wa, cifrador, fake):
    org, dono = agencia
    ctx = _ctx(wa, cifrador, fake)
    await processar(session, dono, "adiciona a Ana no time 11900000002", agora=AGORA, ctx=ctx)
    convite = await session.scalar(select(ConviteTime))
    await processar(session, gestor, f"time:aceitar:{convite.id}", agora=AGORA, ctx=ctx)
    ana = await session.scalar(select(Usuario).where(Usuario.telefone_whatsapp == GESTOR_TEL))
    contas = {c.conta_externa_id: c for c in await session.scalars(
        select(ContaAnuncio).where(ContaAnuncio.organizacao_id == org.id))}  # fmt: skip
    await _com_numeros(session, contas["7001"], 10, 20)  # piorou: R$ 10 para R$ 20
    await _com_numeros(session, contas["7002"], 20, 20)  # estável

    # semana anterior (07 a 13/12): um ponto parado 3 dias e outro resolvido
    for dia in range(8, 11):
        session.add(ResumoDiario(
            organizacao_id=org.id, usuario_id=ana.id, data=datetime(2026, 12, dia).date(),
            status="enviado", vistos=["pixel:x"] if dia == 10 else [],
            itens=[{"chave": "custo_alto:a1", "tipo": "custo_alto", "conta_nome": "Loja Só Dele",
                    "objetos": ["a1"]},
                   {"chave": "pixel:x", "tipo": "pixel", "conta_nome": "Loja Só Dele",
                    "objetos": []}]))  # fmt: skip
    await _entrada(session, ana, datetime(2026, 12, 9, 15, tzinfo=UTC))
    await _entrada(session, ana, datetime(2026, 12, 11, 15, tzinfo=UTC))
    await session.flush()

    partes = await semanal.montar(session, dono, AGORA)
    assert len(partes) == 3
    assert "Resumo da semana do time (07/12 a 13/12)" in partes[0]
    assert "2 conta(s) com investimento" in partes[0] and "R$ 1.400" in partes[0]
    assert "1 conta(s) melhoraram" not in partes[0] and "1 pioraram" in partes[0]
    assert ("Ana: 2 conta(s), 2 ponto(s) apontado(s), 1 resolvido(s), 1 parado(s) 3 dias ou "
            "mais. Usou a IA em 2 dia(s).") in partes[1]  # fmt: skip
    assert "*Clínica Compartilhada* (Ana)" in partes[2] and "R$ 10" in partes[2]
    assert "*Loja Só Dele* (Ana): custo por resultado acima do normal" in partes[2]
    for t in partes:
        assert "—" not in t and "---" not in t

    # envio: dentro da janela vai o texto; segunda chamada na mesma semana não repete
    wa.enviadas.clear()
    r = await semanal.enviar_semanais(session, wa, AGORA)
    assert r.enviados == [str(dono.id)] and [e[1] for e in wa.enviadas] == ["texto"] * 3
    r = await semanal.enviar_semanais(session, wa, AGORA + timedelta(hours=1))
    assert r.enviados == [] and len(wa.enviadas) == 3


async def test_resumo_semanal_fora_da_janela_e_sem_time(session, agencia, gestor, wa, cifrador,
                                                        fake):  # fmt: skip
    _, dono = agencia
    ctx = _ctx(wa, cifrador, fake)
    assert await semanal.montar(session, dono, AGORA) is None  # sem time, nada
    await processar(session, dono, "adiciona a Ana no time 11900000002", agora=AGORA, ctx=ctx)
    convite = await session.scalar(select(ConviteTime))
    await processar(session, gestor, f"time:aceitar:{convite.id}", agora=AGORA, ctx=ctx)

    depois = AGORA + timedelta(days=7)  # outra segunda, dono sem falar há 7 dias
    wa.enviadas.clear()
    r = await semanal.enviar_semanais(session, wa, depois)
    assert r.modelos == [str(dono.id)]
    assert wa.enviadas == [(DONO_TEL, "modelo", semanal.MODELO, semanal.VER)]
    saida = await processar(session, dono, semanal.VER, agora=depois, ctx=ctx)
    assert "Resumo da semana do time" in saida.textos[0]
    linha = await session.scalar(select(ResumoSemanal))
    assert linha.status == "visto"
