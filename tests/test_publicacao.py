# ruff: noqa: F811
"""Post do Instagram como anúncio: link no WhatsApp, proposta, criação pausada com o
próprio post, e os casos em que não dá. Banco de verdade; Meta falsa."""

from datetime import timedelta

import pytest
from sqlalchemy import select
from test_contas import meta
from test_criativo import AGORA, MetaEscrita, _conectar, _ctx, ag, cifrador  # noqa: F401
from test_lote import MetaLote, _subir

from agente_trafego.db.models import AcaoExecutada, StatusAcao
from agente_trafego.escrita import criativo, lote, publicacao
from agente_trafego.grafos.entrada.grafo import processar
from agente_trafego.integracoes.meta.cliente import ErroMeta

LINK = "https://www.instagram.com/reel/AbcReel123x/?igsh=abc"
POST = {"id": "1790001", "tipo": "VIDEO", "elegivel": True, "motivo": None}


@pytest.fixture
async def pronto(session, ag, cifrador):
    fake = MetaEscrita([meta("5511901")])
    fake.posts = {"AbcReel123x": POST}
    await _conectar(session, ag.gestor, cifrador, fake)
    return ag, fake


def test_entende_o_link_e_o_pedido():
    assert publicacao.links(f"sobe esse {LINK} no conjunto quente") == [
        {"tipo": "post", "shortcode": "AbcReel123x", "url": LINK}]  # fmt: skip
    assert publicacao.links("instagram.com/p/AbCdE12/ e instagram.com/marca/reel/XyZ987w/")[1][
        "shortcode"] == "XyZ987w"  # fmt: skip
    assert publicacao.pede_para_subir(LINK)
    assert publicacao.pede_para_subir(f"sobe esse aqui {LINK}")
    assert not publicacao.pede_para_subir(f"olha esse reels do concorrente {LINK}, o que acha?")
    assert not publicacao.pede_para_subir("sobe o vídeo do cliente")


def test_campos_do_criativo_copiam_pagina_perfil_e_botao():
    spec = {"page_id": "pg1", "instagram_user_id": "ig1",
            "link_data": {"link": "https://loja.com", "call_to_action": {"type": "SHOP_NOW"}}}  # fmt: skip
    campos = publicacao.campos_do_criativo(spec, {"id": "m1", "ig": "ig1"})
    assert campos == {"object_id": "pg1", "instagram_user_id": "ig1",
                      "source_instagram_media_id": "m1",
                      "call_to_action": {"type": "SHOP_NOW", "value": {"link": "https://loja.com"}}}  # fmt: skip


async def test_link_vira_proposta_e_confirmacao_cria_pausado_com_o_post(session, pronto,
                                                                        cifrador):  # fmt: skip
    ag, fake = pronto
    ctx = _ctx(cifrador, fake)
    saida = await processar(session, ag.gestor, f"sobe esse {LINK}", agora=AGORA, ctx=ctx)
    assert [b.id for b in saida.botoes] == [criativo.CONFIRMAR, criativo.AJUSTAR,
                                            criativo.CANCELAR]  # fmt: skip
    assert saida.textos[0].startswith('Recebi o post do Instagram. Sugiro subir no conjunto '
                                      '"Público Quente"')  # fmt: skip
    assert "legenda do próprio post" in saida.textos[2]
    assert "01 - Ad 18 - Post Instagram - 10/12/26" in saida.textos[2]
    assert fake.buscados == [("ig1", "AbcReel123x")]
    assert fake.criados == []

    feito = await processar(session, ag.gestor, criativo.CONFIRMAR,
                            agora=AGORA + timedelta(minutes=1), ctx=ctx)  # fmt: skip
    assert "deixei pausado para você ativar" in feito.textos[0]
    assert fake.de("criativo") == [("criativo", {
        "object_id": "pg1", "instagram_user_id": "ig1", "source_instagram_media_id": "1790001",
        "call_to_action": {"type": "WHATSAPP_MESSAGE", "value": {"app_destination": "WHATSAPP"}},
    })]  # fmt: skip
    assert ("imagem", "5511901") not in fake.criados  # nada foi baixado nem subido
    acao = await session.scalar(select(AcaoExecutada))
    assert acao.status == StatusAcao.OK and acao.estado_depois["post_id"] == "1790001"


async def test_post_de_outro_perfil_ou_bloqueado_nao_cria(session, pronto, cifrador):
    ag, fake = pronto
    ctx = _ctx(cifrador, fake)
    fake.posts = {}
    saida = await processar(session, ag.gestor, LINK, agora=AGORA, ctx=ctx)
    assert "anúncio de parceria" in saida.textos[0] and not saida.botoes
    fake.posts = {"AbcReel123x": {**POST, "elegivel": False, "motivo": "música protegida"}}
    saida = await processar(session, ag.gestor, LINK, agora=AGORA, ctx=ctx)
    assert "não deixa esse post virar anúncio (a Meta diz: música protegida)" in saida.textos[0]
    assert fake.criados == []


async def test_sem_permissao_do_instagram_pede_para_reconectar(session, pronto, cifrador):
    ag, fake = pronto
    fake.posts = ErroMeta("missing permissions", codigo=100, subcodigo=33)
    saida = await processar(session, ag.gestor, LINK, agora=AGORA, ctx=_ctx(cifrador, fake))
    assert saida.textos == [publicacao.SEM_PERMISSAO]


async def test_link_em_conversa_sem_pedido_nao_vira_anuncio(session, pronto, cifrador):
    ag, fake = pronto
    saida = await processar(session, ag.gestor, f"olha esse reels {LINK}, o que acha do gancho?",
                            agora=AGORA, ctx=_ctx(cifrador, fake))  # fmt: skip
    assert not getattr(fake, "buscados", [])
    assert criativo.CONFIRMAR not in [b.id for b in saida.botoes or []]


async def test_ajustar_texto_de_post_explica_que_e_a_legenda(session, pronto, cifrador):
    ag, fake = pronto
    ctx = _ctx(cifrador, fake)
    await processar(session, ag.gestor, LINK, agora=AGORA, ctx=ctx)
    await processar(session, ag.gestor, criativo.AJUSTAR, agora=AGORA, ctx=ctx)
    saida = await processar(session, ag.gestor, "troca o texto para promoção de natal com frete",
                            agora=AGORA, ctx=ctx)  # fmt: skip
    assert "legenda do próprio post" in saida.textos[0]


async def test_varios_links_viram_lote(session, ag, cifrador, monkeypatch):
    fake = MetaLote([meta("5511901")])
    fake.posts = {"Aaaaa11": {**POST, "id": "m1"}, "Bbbbb22": {**POST, "id": "m2"}}
    await _conectar(session, ag.gestor, cifrador, fake)
    monkeypatch.setattr(lote, "disparar", lambda chave, ctx: None)
    ctx = _ctx(cifrador, fake)
    texto = ("sobe esses: instagram.com/reel/Aaaaa11/ instagram.com/p/Bbbbb22/ "
             "instagram.com/reel/Ccccc33/")  # fmt: skip
    saida = await processar(session, ag.gestor, texto, agora=AGORA, ctx=ctx)
    assert saida.textos[0].startswith("Recebi 3 posts do Instagram. 1 post ficou de fora")
    assert "a legenda de cada post" in saida.textos[-1]
    await processar(session, ag.gestor, lote.CONFIRMAR, agora=AGORA, ctx=ctx)
    chave = (await session.scalar(select(AcaoExecutada))).chave_idempotencia.rsplit(":", 1)[0]
    texto, _, _ = await _subir(session, chave, fake, cifrador)
    assert texto.startswith("Subi os 2 no seu gerenciador, todos pausados")
    assert [c[1]["source_instagram_media_id"] for c in fake.de("criativo")] == ["m1", "m2"]


async def test_conjunto_so_com_posts_impulsionados_serve_de_referencia(session, pronto, cifrador):
    """Contas que só anunciam posts do Instagram: a referência não tem object_story_spec,
    a página vem do effective_object_story_id."""
    ag, fake = pronto
    fake.ref_post = {"instagram_user_id": "ig9", "source_instagram_media_id": "antigo",
                     "effective_object_story_id": "pg9_123", "object_type": "VIDEO",
                     "call_to_action_type": "VIEW_INSTAGRAM_PROFILE"}  # fmt: skip
    ctx = _ctx(cifrador, fake)
    saida = await processar(session, ag.gestor, f"sobe esse criativo: {LINK}", agora=AGORA, ctx=ctx)
    assert fake.buscados == [("ig9", "AbcReel123x")]
    assert "Destino: o próprio post no Instagram, sem botão" in saida.textos[2]
    assert "mesmo botão" not in saida.textos[2]
    await processar(session, ag.gestor, criativo.CONFIRMAR, agora=AGORA + timedelta(minutes=1),
                    ctx=ctx)  # fmt: skip
    assert fake.de("criativo") == [("criativo", {
        "object_id": "pg9", "instagram_user_id": "ig9", "source_instagram_media_id": "1790001"})]  # fmt: skip


async def test_referencia_post_nao_serve_para_foto(session, pronto, cifrador):
    ag, fake = pronto
    fake.ref_post = {"instagram_user_id": "ig9", "source_instagram_media_id": "antigo",
                     "effective_object_story_id": "pg9_123"}  # fmt: skip
    saida = await criativo.receber_midia(session, ag.gestor, tipo="image", midia_id="m1",
                                         mime="image/jpeg", legenda=None, agora=AGORA,
                                         ctx=_ctx(cifrador, fake))  # fmt: skip
    assert "ainda não sei copiar" in saida.textos[0]


async def test_perfil_sem_acesso_explica_o_que_fazer_na_bm(session, pronto, cifrador):
    ag, fake = pronto
    ctx = _ctx(cifrador, fake)

    async def recusa(*a, validar=False, **k):  # validação passa, a criação é recusada
        if validar:
            return ""
        raise ErroMeta("Permissions error", codigo=200, subcodigo=1487194)

    fake.criar_criativo = recusa
    await processar(session, ag.gestor, LINK, agora=AGORA, ctx=ctx)
    saida = await processar(session, ag.gestor, criativo.CONFIRMAR,
                            agora=AGORA + timedelta(minutes=1), ctx=ctx)  # fmt: skip
    assert "Ativos conectados" in saida.textos[0] and "conectar de novo" not in saida.textos[0]


async def test_sem_acesso_ao_perfil_avisa_antes_da_proposta_com_texto_para_o_cliente(
    session, pronto, cifrador
):
    ag, fake = pronto
    fake.sem_acesso = True
    saida = await processar(session, ag.gestor, LINK, agora=AGORA, ctx=_ctx(cifrador, fake))
    assert not saida.botoes and len(saida.textos) == 3
    assert "@perfil.cliente não está liberado" in saida.textos[0]
    assert saida.textos[1].startswith("Próximo passo: fale com quem administra a BM")
    assert "Atribuir pessoas" in saida.textos[2] and "Anúncios" in saida.textos[2]
    assert fake.criados == []


async def test_validacao_passa_e_proposta_segue(session, pronto, cifrador):
    ag, fake = pronto
    saida = await processar(session, ag.gestor, LINK, agora=AGORA, ctx=_ctx(cifrador, fake))
    assert len(fake.validados) == 1 and fake.criados == []
    assert criativo.CONFIRMAR in [b.id for b in saida.botoes]
