# ruff: noqa: F811
"""Vários criativos de uma vez: uma proposta para o lote, envio pausado de todos, arquivo
ruim que não derruba o resto, divisão entre conjuntos, toque duplo e retomada."""

import pytest
from sqlalchemy import select
from test_contas import meta
from test_criativo import AGORA, MetaEscrita, _conectar, _ctx, ag, cifrador  # noqa: F401

from agente_trafego.canais.whatsapp.payload import MensagemRecebida
from agente_trafego.canais.whatsapp.resposta import _lote_de_midias
from agente_trafego.db.models import AcaoExecutada, DirecaoMensagem, StatusAcao
from agente_trafego.db.repositorios import registrar_mensagem
from agente_trafego.escrita import lote
from agente_trafego.grafos.entrada.grafo import processar


class MetaLote(MetaEscrita):
    def __init__(self, contas):
        super().__init__(contas)
        self.n = 0
        self.conjunto_do = {}

    async def iniciar_video(self, conta_id, dados, mime, nome):
        self.criados.append(("video", conta_id))
        return f"v{len(self.de('video'))}"

    async def estado_video(self, video_id):
        return {"pronto": True, "erro": False, "miniatura": f"https://x/{video_id}.jpg"}

    async def criar_anuncio_pausado(self, conta_id, conjunto_id, criativo_id, nome):
        self.n += 1
        self.criados.append(("anuncio", conjunto_id, nome))
        self.conjunto_do[f"ad{self.n}"] = conjunto_id
        return f"ad{self.n}"

    async def ler_anuncio(self, anuncio_id):
        return {"id": anuncio_id, "status": "PAUSED", "adset_id": self.conjunto_do[anuncio_id]}


class WhatsAppLote:
    """Foto pelo id f*, vídeo pelo id v*; `ruins` devolve um formato que a Meta recusa."""

    def __init__(self, ruins=()):
        self.ruins = set(ruins)

    async def baixar_midia(self, midia_id):
        if midia_id in self.ruins:
            return b"x", "image/heic"
        return b"x" * 100, "video/mp4" if midia_id.startswith("v") else "image/jpeg"


def _midias(fotos=5, videos=1):
    return ([{"id": f"f{i}", "tipo": "image", "mime": "image/jpeg"} for i in range(1, fotos + 1)]
            + [{"id": f"v{i}", "tipo": "video", "mime": "video/mp4"}
               for i in range(1, videos + 1)])  # fmt: skip


@pytest.fixture
async def pronto(session, ag, cifrador, monkeypatch):
    fake = MetaLote([meta("5511901")])
    await _conectar(session, ag.gestor, cifrador, fake)
    disparados = []
    monkeypatch.setattr(lote, "disparar", lambda chave, ctx: disparados.append(chave))
    return ag, fake, disparados


async def _subir(session, chave, fake, cifrador, wa=None):
    async def sem_espera(_):
        return None

    return await lote.processar_lote(session, chave, whatsapp=wa or WhatsAppLote(),
                                     cifrador=cifrador, fabrica=fake, dormir=sem_espera)  # fmt: skip


async def test_lote_vira_uma_proposta_e_sobe_tudo_pausado(session, pronto, cifrador):
    ag, fake, disparados = pronto
    ctx = _ctx(cifrador, fake, wa=WhatsAppLote())
    saida = await lote.receber_lote(session, ag.gestor, midias=_midias(), legenda=None,
                                    agora=AGORA, ctx=ctx)  # fmt: skip
    assert [b.id for b in saida.botoes] == [lote.CONFIRMAR, lote.AJUSTAR, lote.CANCELAR]
    assert len(saida.textos) == 3
    assert saida.textos[0].startswith("Recebi 5 fotos e 1 vídeo.")
    assert 'todos no conjunto "Público Quente"' in saida.textos[0]
    assert "levas de 4 a 6" in saida.textos[1] and "2 anúncios ativos" in saida.textos[1]
    assert "todos pausados" in saida.textos[2]
    assert (
        "01 - Ad 18 - Imagem nova - 10/12/26 até 01 - Ad 23 - Video novo - 10/12/26"
        in saida.textos[2]
    )
    for t in saida.textos:
        assert "—" not in t and "---" not in t
    assert fake.criados == []

    inicio = await processar(session, ag.gestor, lote.CONFIRMAR, agora=AGORA, ctx=ctx)
    assert inicio.textos[0].startswith("Subindo os 6.") and "vídeos" in inicio.textos[0]
    assert len(disparados) == 1
    duplo = await processar(session, ag.gestor, lote.CONFIRMAR, agora=AGORA, ctx=ctx)
    assert "Já estou subindo" in duplo.textos[0] and len(disparados) == 1

    texto, link, usuario = await _subir(session, disparados[0], fake, cifrador)
    assert texto.startswith(
        'Subi os 6 no seu gerenciador, todos pausados, no conjunto "Público Quente".'
    )
    assert "levas de 4 a 6" in texto and usuario.id == ag.gestor.id
    assert link and "selected_adset_ids=s1" in link[1]
    assert [c[1] for c in fake.de("anuncio")] == ["s1"] * 6
    video_spec = [c[1] for c in fake.de("criativo")][-1]
    assert video_spec["video_data"]["video_id"] == "v1"
    acoes = list(await session.scalars(select(AcaoExecutada)))
    assert len(acoes) == 6 and all(a.status == StatusAcao.OK for a in acoes)


async def test_arquivo_ruim_nao_derruba_o_lote(session, pronto, cifrador):
    ag, fake, disparados = pronto
    ctx = _ctx(cifrador, fake, wa=WhatsAppLote())
    await lote.receber_lote(session, ag.gestor, midias=_midias(4, 0), legenda=None, agora=AGORA,
                            ctx=ctx)  # fmt: skip
    await processar(session, ag.gestor, lote.CONFIRMAR, agora=AGORA, ctx=ctx)
    texto, _, _ = await _subir(session, disparados[0], fake, cifrador, wa=WhatsAppLote(["f3"]))
    assert texto.startswith("Subi 3 de 4 no seu gerenciador, todos pausados")
    assert "Ficou de fora: a foto 3 (formato que a Meta não aceita" in texto
    assert len(fake.de("anuncio")) == 3


async def test_fotos_num_conjunto_e_videos_em_outro(session, pronto, cifrador):
    ag, fake, disparados = pronto
    ctx = _ctx(cifrador, fake, wa=WhatsAppLote())
    saida = await lote.receber_lote(session, ag.gestor, midias=_midias(3, 2),
                                    legenda="fotos no público quente, vídeos no público frio",
                                    agora=AGORA, ctx=ctx)  # fmt: skip
    assert 'Divido assim: 3 no "Público Quente"' in saida.textos[0]
    assert '2 no "Público Frio"' in saida.textos[0]
    await processar(session, ag.gestor, lote.CONFIRMAR, agora=AGORA, ctx=ctx)
    texto, link, _ = await _subir(session, disparados[0], fake, cifrador)
    assert 'assim: 3 no "Público Quente", 2 no "Público Frio"' in texto and link is None
    assert [c[1] for c in fake.de("anuncio")] == ["s1", "s1", "s1", "s2", "s2"]


async def test_ajustar_para_dividir_entre_dois_conjuntos(session, pronto, cifrador):
    ag, fake, _ = pronto
    ctx = _ctx(cifrador, fake, wa=WhatsAppLote())
    await lote.receber_lote(session, ag.gestor, midias=_midias(4, 0), legenda=None, agora=AGORA,
                            ctx=ctx)  # fmt: skip
    pergunta = await processar(session, ag.gestor, lote.AJUSTAR, agora=AGORA, ctx=ctx)
    assert "divide entre X e Y" in pergunta.textos[0]
    nova = await processar(session, ag.gestor, "divide entre o público quente e o público frio",
                           agora=AGORA, ctx=ctx)  # fmt: skip
    assert 'Divido assim: 2 no "Público Quente"' in nova.textos[0]
    assert '2 no "Público Frio"' in nova.textos[0]


async def test_retomada_continua_sem_repetir(session, pronto, cifrador):
    ag, fake, disparados = pronto
    ctx = _ctx(cifrador, fake, wa=WhatsAppLote())
    await lote.receber_lote(session, ag.gestor, midias=_midias(4, 0), legenda=None, agora=AGORA,
                            ctx=ctx)  # fmt: skip
    await processar(session, ag.gestor, lote.CONFIRMAR, agora=AGORA, ctx=ctx)
    linhas = list(await session.scalars(select(AcaoExecutada).order_by(
        AcaoExecutada.chave_idempotencia)))  # fmt: skip
    # O servidor caiu: o primeiro já estava criado e a foto do segundo já tinha subido.
    linhas[0].status = StatusAcao.OK
    linhas[0].estado_depois = {"image_hash": "h0", "criativo_id": "cr0", "anuncio_id": "ad0"}
    linhas[1].estado_depois = {"image_hash": "h-antiga"}
    await session.flush()
    texto, _, _ = await _subir(session, disparados[0], fake, cifrador)
    assert texto.startswith("Subi os 4 no seu gerenciador")
    assert len(fake.de("imagem")) == 2 and len(fake.de("anuncio")) == 3
    assert fake.de("criativo")[0][1]["link_data"]["image_hash"] == "h-antiga"


async def test_escrita_desligada_e_assistente(session, pronto, cifrador):
    ag, fake, _ = pronto
    desligada = await lote.receber_lote(session, ag.gestor, midias=_midias(), legenda=None,
                                        agora=AGORA, ctx=_ctx(cifrador, fake, ativa=False))  # fmt: skip
    assert "não estou subindo anúncios" in desligada.textos[0]
    assistente = await lote.receber_lote(session, ag.assistente, midias=_midias(), legenda=None,
                                         agora=AGORA, ctx=_ctx(cifrador, fake))  # fmt: skip
    assert "consulta" in assistente.textos[0]


def test_distribuir_entende_os_pedidos():
    conj = [("s1", "Público Quente"), ("s2", "Público Frio"), ("s3", "Remarketing Site")]
    assert lote.distribuir("fotos no quente e vídeos no remarketing", conj) == {
        "image": ["s1"], "video": ["s3"]}  # fmt: skip
    assert lote.distribuir("divide entre público quente e remarketing", conj) == {
        "image": ["s1", "s3"], "video": ["s1", "s3"]}  # fmt: skip
    assert lote.distribuir("sobe tudo no remarketing", conj) == {"image": ["s3"], "video": ["s3"]}
    assert lote.distribuir("sobe essas aí", conj) is None and lote.distribuir(None, conj) is None


async def test_rajada_de_midias_vira_um_lote_so(session, ag):
    async def chega(wa_id, tipo="image", legenda=None):
        await registrar_mensagem(session, organizacao_id=ag.gestor.organizacao_id,
                                 usuario_id=ag.gestor.id, wa_message_id=wa_id,
                                 direcao=DirecaoMensagem.ENTRADA, tipo=tipo, conteudo=legenda,
                                 midia={"id": f"m-{wa_id}", "mime": "image/jpeg"})  # fmt: skip
        return MensagemRecebida(wa_id, "551190", tipo, legenda, "pn", f"m-{wa_id}", "image/jpeg")

    await registrar_mensagem(session, organizacao_id=ag.gestor.organizacao_id,
                             usuario_id=ag.gestor.id, wa_message_id="saida-antiga",
                             direcao=DirecaoMensagem.SAIDA, tipo="text", conteudo="oi")  # fmt: skip
    primeira = await chega("w1", legenda="sobe na conta")
    await chega("w2")
    ultima = await chega("w3", tipo="video")
    assert await _lote_de_midias(session, primeira, ag.gestor.id) is None
    juntas = await _lote_de_midias(session, ultima, ag.gestor.id)
    assert [m["id"] for m in juntas] == ["m-w1", "m-w2", "m-w3"]
    assert juntas[0]["legenda"] == "sobe na conta" and juntas[2]["tipo"] == "video"
