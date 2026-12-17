"""Subir foto ou vídeo do WhatsApp como anúncio pausado num conjunto existente.

Banco de verdade, Meta e WhatsApp falsos: a proposta escolhe o conjunto pelos números,
a confirmação cria tudo pausado e registra, e as travas (confirmação vencida, toque
duplo, escrita desligada, assistente, falha no meio) seguram o que precisam segurar.
"""

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from llm_falso import FakeLLM
from sqlalchemy import select
from test_contas import Agencia, meta
from test_meta_conexao import FakeMeta

from agente_trafego.canais.whatsapp.payload import extrair_mensagens
from agente_trafego.db import anuncios as repo_anuncios
from agente_trafego.db.models import AcaoExecutada, StatusAcao
from agente_trafego.escrita import criativo
from agente_trafego.escrita.analise import SpecInvalida, montar_spec, proximo_nome
from agente_trafego.grafos.entrada.grafo import Contexto, processar
from agente_trafego.integracoes import base
from agente_trafego.integracoes.meta.cliente import ErroMeta
from agente_trafego.integracoes.meta.conexao import conectar_meta
from agente_trafego.seguranca.cripto import CifradorLocal

AGORA = datetime(2026, 12, 10, 15, tzinfo=UTC)
HOJE = AGORA.date()
T = base.TipoObjeto
CONVERSA = "onsite_conversion.messaging_conversation_started_7d"
SPEC = {
    "page_id": "pg1",
    "instagram_user_id": "ig1",
    "link_data": {
        "link": "https://api.whatsapp.com/send",
        "message": "Camisetas personalizadas com entrega rápida",
        "name": "Fale com a gente",
        "call_to_action": {"type": "WHATSAPP_MESSAGE", "value": {"app_destination": "WHATSAPP"}},
        "image_hash": "antigo",
    },
}


def metrica(anuncio, conjunto, dia, conversas, gasto):
    return base.MetricaDiaria(
        anuncio_externo_id=anuncio, data=dia, gasto=Decimal(gasto), impressoes=1000,
        alcance=800, cliques=20, cliques_link=15, conversoes=Decimal(0), receita=Decimal(0),
        acoes={"conversao_principal": None, "acoes": {CONVERSA: str(conversas)}, "valores": {}},
        conjunto_externo_id=conjunto, campanha_externo_id="c1",
    )  # fmt: skip


class MetaEscrita(FakeMeta):
    def __init__(self, contas, spec=SPEC, falhar_anuncio=False, status_lido="PAUSED"):
        super().__init__(contas=contas)
        self.spec, self.falhar_anuncio, self.status_lido = spec, falhar_anuncio, status_lido
        self.criados = []

    async def criativo_do_anuncio(self, anuncio_id):
        if getattr(self, "ref_post", None):
            return {"id": anuncio_id, "creative": {"id": "cr0", **self.ref_post}}
        return {"id": anuncio_id, "creative": {"id": "cr0", "object_story_spec": self.spec}}

    async def subir_imagem(self, conta_id, dados):
        self.criados.append(("imagem", conta_id))
        return {"hash": "h1", "url": "https://x/h1.jpg"}

    async def subir_video(self, conta_id, dados, mime, nome):
        self.criados.append(("video", conta_id))
        return {"id": "v1", "miniatura": "https://x/v1.jpg"}

    async def criar_criativo(self, conta_id, nome, spec, campos=None, validar=False):
        if validar:
            self.validados = [*getattr(self, "validados", []), campos]
            if getattr(self, "sem_acesso", False):
                raise ErroMeta("Permissions error", codigo=200, subcodigo=1487194)
            return ""
        self.criados.append(("criativo", spec if campos is None else campos))
        return "cr1"

    async def nome_do_perfil(self, ig_id):
        return "perfil.cliente"

    async def post_do_instagram(self, ig_id, shortcode):
        posts = getattr(self, "posts", {})
        if isinstance(posts, Exception):
            raise posts
        self.buscados = [*getattr(self, "buscados", []), (ig_id, shortcode)]
        return posts.get(shortcode)

    async def automacoes_do_anuncio(self, anuncio_id):
        return list(getattr(self, "ligadas", []))

    async def criar_anuncio_pausado(self, conta_id, conjunto_id, criativo_id, nome):
        if self.falhar_anuncio:
            raise ErroMeta("Invalid parameter", codigo=100)
        self.criados.append(("anuncio", conjunto_id, nome))
        return "ad1"

    async def ler_anuncio(self, anuncio_id):
        conjunto = next(c[1] for c in self.criados if c[0] == "anuncio")
        return {"id": anuncio_id, "status": self.status_lido, "adset_id": conjunto}

    def de(self, tipo):
        return [c for c in self.criados if c[0] == tipo]


class WhatsAppMidia:
    def __init__(self, mime="image/jpeg", tamanho=100):
        self.mime, self.tamanho = mime, tamanho

    async def baixar_midia(self, midia_id):
        return b"x" * self.tamanho, self.mime


@pytest.fixture
def cifrador():
    return CifradorLocal(os.urandom(32))


@pytest.fixture
async def ag(session):
    ag = await Agencia.criar(session, "A", "551190")
    objetos = [
        base.ObjetoAnuncioDados(T.CAMPANHA, "c1", None, "Vendas Camisetas", "active"),
        base.ObjetoAnuncioDados(T.CONJUNTO, "s1", "c1", "Público Quente", "active", Decimal(25)),
        base.ObjetoAnuncioDados(T.CONJUNTO, "s2", "c1", "Público Frio", "active", Decimal(15)),
        base.ObjetoAnuncioDados(T.ANUNCIO, "a1", "s1", "01 - Ad 16 - BLACK 04", "active"),
        base.ObjetoAnuncioDados(T.ANUNCIO, "a2", "s1", "01 - Ad 17 - BLACK 05", "active"),
        base.ObjetoAnuncioDados(T.ANUNCIO, "a3", "s2", "02 - Ad 09 - FRIO", "active"),
    ]  # fmt: skip
    await repo_anuncios.gravar_objetos(session, ag.conta, objetos)
    dias = [HOJE - timedelta(days=k) for k in range(1, 15)]
    await repo_anuncios.gravar_metricas(
        session,
        ag.conta,
        [metrica("a1", "s1", d, 5, "20") for d in dias]
        + [metrica("a2", "s1", d, 1, "10") for d in dias]
        + [metrica("a3", "s2", d, 1, "30") for d in dias],
    )
    return ag


async def _conectar(session, usuario, cifrador, fake):
    await conectar_meta(session, usuario=usuario, token=f"EAA{usuario.nome}", cifrador=cifrador,
                        fabrica_meta=fake)  # fmt: skip
    await session.flush()


def _ctx(cifrador, fake, wa=None, ativa=True):
    return Contexto(llm=FakeLLM(), whatsapp=wa or WhatsAppMidia(), cifrador=cifrador,
                    fabrica=fake, escrita_ativa=ativa)  # fmt: skip


async def _midia(session, usuario, ctx, legenda=None, tipo="image", agora=AGORA):
    return await criativo.receber_midia(session, usuario, tipo=tipo, midia_id="m1",
                                        mime="image/jpeg", legenda=legenda, agora=agora,
                                        ctx=ctx)  # fmt: skip


@pytest.fixture
async def pronto(session, ag, cifrador):
    fake = MetaEscrita([meta("5511901")])
    await _conectar(session, ag.gestor, cifrador, fake)
    return ag, fake


async def test_imagem_vira_proposta_e_confirmacao_cria_pausado(session, pronto, cifrador):
    ag, fake = pronto
    ctx = _ctx(cifrador, fake)
    saida = await _midia(session, ag.gestor, ctx)
    assert [b.id for b in saida.botoes] == [criativo.CONFIRMAR, criativo.AJUSTAR,
                                            criativo.CANCELAR]  # fmt: skip
    assert len(saida.textos) == 3
    assert '"Público Quente"' in saida.textos[0] and "custo por resultado" in saida.textos[0]
    assert "aprendizado" in saida.textos[1]
    assert "pausado" in saida.textos[2] and "Destino: WhatsApp" in saida.textos[2]
    assert "01 - Ad 18 - Imagem nova - 10/12/26" in saida.textos[2]
    for t in saida.textos:
        assert "—" not in t and "---" not in t
    assert fake.criados == []  # nada é criado antes do sim

    feito = await processar(session, ag.gestor, criativo.CONFIRMAR,
                            agora=AGORA + timedelta(minutes=2), ctx=ctx)  # fmt: skip
    assert "deixei pausado para você ativar" in feito.textos[0]
    assert feito.link and "selected_ad_ids=ad1" in feito.link[1]
    assert fake.de("anuncio") == [("anuncio", "s1", "01 - Ad 18 - Imagem nova - 10/12/26")]
    spec = fake.de("criativo")[0][1]
    assert spec["page_id"] == "pg1" and spec["instagram_user_id"] == "ig1"
    assert spec["link_data"]["image_hash"] == "h1"
    assert spec["link_data"]["call_to_action"]["type"] == "WHATSAPP_MESSAGE"
    acao = await session.scalar(select(AcaoExecutada))
    assert acao.status == StatusAcao.OK and acao.objeto_externo_id == "ad1"
    assert acao.pedido_por == ag.gestor.id and acao.estado_depois["criativo_id"] == "cr1"

    # toque duplo: não cria de novo
    de_novo = await processar(session, ag.gestor, criativo.CONFIRMAR,
                              agora=AGORA + timedelta(minutes=3), ctx=ctx)  # fmt: skip
    assert "já foi criado" in de_novo.textos[0]
    assert len(fake.de("anuncio")) == 1


async def test_video_copia_destino_para_video_data(session, pronto, cifrador):
    ag, fake = pronto
    ctx = _ctx(cifrador, fake, wa=WhatsAppMidia(mime="video/mp4"))
    await _midia(session, ag.gestor, ctx, tipo="video")
    await processar(session, ag.gestor, criativo.CONFIRMAR, agora=AGORA, ctx=ctx)
    spec = fake.de("criativo")[0][1]
    assert spec["video_data"]["video_id"] == "v1"
    assert spec["video_data"]["image_url"] == "https://x/v1.jpg"
    assert spec["video_data"]["message"] == SPEC["link_data"]["message"]


async def test_confirmacao_vencida_nao_cria(session, pronto, cifrador):
    ag, fake = pronto
    ctx = _ctx(cifrador, fake)
    await _midia(session, ag.gestor, ctx)
    saida = await processar(session, ag.gestor, criativo.CONFIRMAR,
                            agora=AGORA + timedelta(minutes=16), ctx=ctx)  # fmt: skip
    assert saida.textos == [criativo.VENCEU] and fake.criados == []


async def test_cancelar_nao_cria(session, pronto, cifrador):
    ag, fake = pronto
    ctx = _ctx(cifrador, fake)
    await _midia(session, ag.gestor, ctx)
    saida = await processar(session, ag.gestor, criativo.CANCELAR, agora=AGORA, ctx=ctx)
    assert saida.textos == [criativo.CANCELADO] and fake.criados == []


async def test_escrita_desligada_nao_propoe_nem_cria(session, pronto, cifrador):
    ag, fake = pronto
    saida = await _midia(session, ag.gestor, _ctx(cifrador, fake, ativa=False))
    assert saida.textos == [criativo.DESLIGADA] and fake.criados == []


async def test_assistente_so_consulta(session, pronto, cifrador):
    ag, fake = pronto
    saida = await _midia(session, ag.assistente, _ctx(cifrador, fake))
    assert saida.textos == [criativo.SO_CONSULTA]


async def test_falha_no_meio_e_contada_como_foi(session, ag, cifrador):
    fake = MetaEscrita([meta("5511901")], falhar_anuncio=True)
    await _conectar(session, ag.gestor, cifrador, fake)
    ctx = _ctx(cifrador, fake)
    await _midia(session, ag.gestor, ctx)
    saida = await processar(session, ag.gestor, criativo.CONFIRMAR, agora=AGORA, ctx=ctx)
    assert "montei o criativo, mas a Meta recusou criar o anúncio" in saida.textos[0]
    assert "nada está ativo" in saida.textos[0]
    acao = await session.scalar(select(AcaoExecutada))
    assert acao.status == StatusAcao.PARCIAL and "Invalid parameter" in acao.erro


async def test_conferencia_diferente_avisa(session, ag, cifrador):
    fake = MetaEscrita([meta("5511901")], status_lido="ACTIVE")
    await _conectar(session, ag.gestor, cifrador, fake)
    ctx = _ctx(cifrador, fake)
    await _midia(session, ag.gestor, ctx)
    saida = await processar(session, ag.gestor, criativo.CONFIRMAR, agora=AGORA, ctx=ctx)
    assert "Confere no Gerenciador" in saida.textos[0]
    assert (await session.scalar(select(AcaoExecutada))).status == StatusAcao.DIVERGENTE


async def test_video_grande_demais_nao_sobe(session, pronto, cifrador):
    ag, fake = pronto
    ctx = _ctx(cifrador, fake, wa=WhatsAppMidia(mime="video/mp4", tamanho=17 * 1024 * 1024))
    await _midia(session, ag.gestor, ctx, tipo="video")
    saida = await processar(session, ag.gestor, criativo.CONFIRMAR, agora=AGORA, ctx=ctx)
    assert "passou do limite" in saida.textos[0] and fake.criados == []
    assert (await session.scalar(select(AcaoExecutada))).status == StatusAcao.BLOQUEADA


async def test_legenda_que_cita_conjunto_manda_nele(session, pronto, cifrador):
    ag, fake = pronto
    saida = await _midia(session, ag.gestor, _ctx(cifrador, fake), legenda="sobe no público frio")
    assert '"Público Frio"' in saida.textos[0]


async def test_ajustar_texto_e_trocar_de_conjunto(session, pronto, cifrador):
    ag, fake = pronto
    ctx = _ctx(cifrador, fake)
    await _midia(session, ag.gestor, ctx)
    pergunta = await processar(session, ag.gestor, criativo.AJUSTAR, agora=AGORA, ctx=ctx)
    assert "texto novo" in pergunta.textos[0]
    novo = "Black Friday: camisetas com 30% de desconto só hoje"
    saida = await processar(session, ag.gestor, novo, agora=AGORA, ctx=ctx)
    assert f'"{novo}"' in saida.textos[0] and saida.botoes
    await processar(session, ag.gestor, criativo.AJUSTAR, agora=AGORA, ctx=ctx)
    outra = await processar(session, ag.gestor, "prefiro no publico frio", agora=AGORA, ctx=ctx)
    assert '"Público Frio"' in outra.textos[0]
    await processar(session, ag.gestor, criativo.CONFIRMAR, agora=AGORA, ctx=ctx)
    assert fake.de("anuncio")[0][1] == "s2"
    assert fake.de("criativo")[0][1]["link_data"]["message"] == novo


async def test_varias_contas_pergunta_qual(session, ag, cifrador):
    fake = MetaEscrita([meta("5511901"), meta("5511902")])
    await _conectar(session, ag.admin, cifrador, fake)
    ctx = _ctx(cifrador, fake)
    pergunta = await _midia(session, ag.admin, ctx)
    assert "Em qual conta" in pergunta.textos[0] and "1. Conta 5511901" in pergunta.textos[0]
    saida = await processar(session, ag.admin, "1", agora=AGORA, ctx=ctx)
    assert '"Público Quente"' in saida.textos[0] and saida.botoes


async def test_mudar_de_assunto_larga_a_proposta(session, pronto, cifrador):
    ag, fake = pronto
    ctx = _ctx(cifrador, fake)
    await _midia(session, ag.gestor, ctx)
    assert await criativo.responder(session, ag.gestor, "como está a conta?", agora=AGORA,
                                    ctx=ctx) is None  # fmt: skip
    vencida = await criativo.responder(session, ag.gestor, criativo.CONFIRMAR, agora=AGORA,
                                       ctx=ctx)  # fmt: skip
    assert vencida.textos == [criativo.VENCEU] and fake.criados == []


def test_proximo_nome_segue_o_padrao_da_conta():
    conta = ["01 - Ad 16 - BLACK 04", "02 - Ad 09 - FRIO", "Outro"]
    hoje = HOJE
    assert proximo_nome(conta, ["02 - Ad 09 - FRIO"], "video", hoje) == (
        "02 - Ad 17 - Video novo - 10/12/26"
    )
    assert proximo_nome(["Sem padrão"], [], "image", hoje) == "Imagem nova - 10/12/26"
    assert proximo_nome(["Ad 09"], [], "image", hoje) == "Ad 10 - Imagem nova - 10/12/26"


def test_montar_spec_recusa_o_que_nao_da_para_copiar():
    with pytest.raises(SpecInvalida):
        montar_spec({"page_id": "p"})  # publicação impulsionada
    with pytest.raises(SpecInvalida):
        montar_spec({"link_data": {"link": "x"}})  # sem página
    with pytest.raises(SpecInvalida):
        montar_spec({"page_id": "p", "link_data": {"child_attachments": [{}], "link": "x"}})


def test_montar_spec_de_video_para_imagem_usa_link_do_botao():
    base_video = {
        "page_id": "p",
        "video_data": {
            "message": "m",
            "title": "t",
            "call_to_action": {"type": "LEARN_MORE", "value": {"link": "https://site.com"}},
        },
    }
    spec = montar_spec(base_video, image_hash="h", texto="novo")
    assert spec["link_data"] == {"link": "https://site.com", "message": "novo", "name": "t",
                                 "call_to_action": base_video["video_data"]["call_to_action"],
                                 "image_hash": "h"}  # fmt: skip


def test_payload_traz_id_e_tipo_da_midia():
    payload = {"object": "whatsapp_business_account", "entry": [{"changes": [{
        "field": "messages", "value": {"metadata": {"phone_number_id": "pn"}, "messages": [{
            "id": "w1", "from": "55", "type": "video",
            "video": {"id": "mid", "mime_type": "video/mp4", "caption": "sobe"}}]}}]}]}  # fmt: skip
    [m] = extrair_mensagens(payload)
    assert (m.midia_id, m.mime, m.texto) == ("mid", "video/mp4", "sobe")


async def test_criativo_que_ja_rodou_mal_ganha_alerta_e_nome_antigo(session, pronto, cifrador):
    ag, fake = pronto
    saida = await _midia(session, ag.gestor, _ctx(cifrador, fake),
                         legenda="já rodou antes como 02 - ad 09 - frio, sobe de novo")  # fmt: skip
    assert '"Público Frio"' in saida.textos[0]
    alerta = saida.textos[1]
    assert alerta.startswith('Esse criativo já rodou como "02 - Ad 09 - FRIO"')
    assert "R$ 30,00 por conversa" in alerta and "média da conta" in alerta
    assert "no mesmo conjunto com o mesmo texto tende a repetir" in alerta
    assert "Nome: 02 - Ad 18 - FRIO - 10/12/26" in saida.textos[2]
    assert len(saida.textos) == 3


async def test_criativo_que_foi_bem_sugere_reativar(session, pronto, cifrador):
    ag, fake = pronto
    saida = await _midia(session, ag.gestor, _ctx(cifrador, fake),
                         legenda="esse é o mesmo do ad 16")  # fmt: skip
    assert "Ele foi bem. Reativar o anúncio antigo" in saida.textos[1]


def test_anuncio_citado_por_numero_prefixo_e_nome():
    from agente_trafego.escrita.analise import anuncio_citado, rotulo_do_nome

    ads = [("x", "01 - Ad 17 - uniforme camisa 02"), ("y", "09 - Ad 17 - outro"),
           ("z", "02 - Ad 09 - FRIO")]  # fmt: skip
    assert anuncio_citado(ads, "estava como 01 - ad 17 - uniforme") == "x"
    assert anuncio_citado(ads, "era o ad 17") is None  # dois "Ad 17": ambíguo
    assert anuncio_citado(ads, "o da uniforme camisa") == "x"
    assert anuncio_citado(ads, "sobe esse") is None
    assert rotulo_do_nome("01 - Ad 17 - uniforme camisa 02 - 04/11/26") == "uniforme camisa 02"
    assert rotulo_do_nome("Ad 3") is None


async def test_automacao_que_a_meta_manteve_ligada_vira_aviso(session, pronto, cifrador):
    ag, fake = pronto
    fake.ligadas = ["música automática"]
    ctx = _ctx(cifrador, fake)
    await _midia(session, ag.gestor, ctx)
    feito = await processar(session, ag.gestor, criativo.CONFIRMAR,
                            agora=AGORA + timedelta(minutes=2), ctx=ctx)  # fmt: skip
    assert "deixei pausado" in feito.textos[0]
    assert "música automática" in feito.textos[1] and "Criativo Advantage+" in feito.textos[1]
    acao = await session.scalar(select(AcaoExecutada))
    assert acao.estado_depois["automacoes_ligadas"] == ["música automática"]
