"""Peças da conversa que não precisam de banco: números, segredos, LLM estruturado,
botões e áudio no WhatsApp, transcrição."""

import io
import json
from datetime import date
from types import SimpleNamespace

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel

from agente_trafego.canais.whatsapp.cliente import WhatsAppCloudAPI
from agente_trafego.canais.whatsapp.payload import extrair_mensagens
from agente_trafego.canais.whatsapp.transcricao import (
    TAMANHO_MAXIMO,
    AudioLongo,
    SemTranscricao,
    TranscribeAWS,
    get_transcritor,
)
from agente_trafego.config import Settings
from agente_trafego.grafos.comando.ferramentas import data_limite, nome_resultado, periodo_padrao
from agente_trafego.grafos.comando.nos.registrar import resposta_confirmacao
from agente_trafego.grafos.comando.nos.resolver import escolher_opcao, normalizar
from agente_trafego.grafos.comando.numeros import (
    Numeros,
    numeros_estranhos,
    percentual,
    reais,
    tokens_numericos,
)
from agente_trafego.grafos.entrada.grafo import parece_segredo
from agente_trafego.llm.base import FormatoInvalido, LLMRecusou
from agente_trafego.llm.claude import ClaudeMensagens, formato_enviado

# --- números ---


def test_formatos():
    assert reais(1234.5) == "R$ 1.234,50"
    assert percentual(0.183) == "18%" and percentual(-0.05, sinal=True) == "−5%"
    assert percentual(0.0096, casas=2) == "0,96%"


@pytest.mark.parametrize(
    ("texto", "entrada", "estranhos"),
    [
        ("custou R$ 6,10", "R$ 6,10", []),
        ("custou 6,1", "R$ 6,10", []),  # mesmo número, escrito diferente
        ("custou 1234.5", "R$ 1.234,50", []),
        ("subiu 18%", "subiu 17%", ["18"]),
        ("em 10 dias", "1 dia", ["10"]),  # zero de inteiro conta
        ("{n1} e {n2}", "", []),  # marcadores não são números do LLM
        ("o Ad 34 e a campanha 2025", "Ad 34 · Campanha Natal 2025", []),
    ],
)
def test_numeros_estranhos(texto, entrada, estranhos):
    assert numeros_estranhos(texto, entrada) == estranhos


@given(st.decimals(min_value=0, max_value=10**7, places=2, allow_nan=False))
def test_todo_valor_formatado_passa_no_guardrail(v):
    n = Numeros()
    marcador = n.reais(v)
    texto_llm = f"O valor foi {reais(v)}."
    assert numeros_estranhos(texto_llm, marcador) == []


def test_substituir_aponta_marcador_desconhecido():
    n = Numeros()
    n.reais(10)
    texto, desconhecidos = n.substituir("A {n1} e {n7}")
    assert texto == "A R$ 10,00 e {n7}" and desconhecidos == ["{n7}"]
    assert tokens_numericos("R$ 10,00") >= {"1000", "10"}


# --- segredos ---


@pytest.mark.parametrize(
    "texto",
    ["EAA" + "Ab1" * 20, "chave sk-ant-api03-" + "x" * 30, "AKIAABCDEFGHIJKLMNOP",
     "token: " + "a1B2" * 20],
)  # fmt: skip
def test_parece_segredo(texto):
    assert parece_segredo(texto)


@pytest.mark.parametrize(
    "texto",
    ["como tá a conta?", "act_1234567890", "https://exemplo.com/produto/camiseta-azul",
     "o anúncio [VND] F - ABO - Camisetas Personalizadas - 20/03/25 cansou?"],
)  # fmt: skip
def test_nao_confunde_texto_comum_com_segredo(texto):
    assert not parece_segredo(texto)


# --- pequenas peças ---


def test_escolher_opcao():
    opcoes = [{"rotulo": "Loja Bella"}, {"rotulo": "Clínica Sorriso"}]
    assert escolher_opcao("opcao:1", opcoes) == opcoes[1]
    assert escolher_opcao("1", opcoes) == opcoes[0]
    assert escolher_opcao("clinica sorriso", opcoes) == opcoes[1]
    assert escolher_opcao("9", opcoes) is None and escolher_opcao("opcao:5", opcoes) is None
    assert escolher_opcao("outra coisa", opcoes) is None
    assert normalizar("  Clínica   SORRISO ") == "clinica sorriso"


def test_resposta_confirmacao():
    assert resposta_confirmacao("Sim!") is True and resposta_confirmacao("confirmar") is True
    assert resposta_confirmacao("não") is False and resposta_confirmacao("cancelar") is False
    assert resposta_confirmacao("e o CTR?") is None


def test_datas_e_periodo():
    hoje = date(2026, 12, 10)
    assert data_limite("20/12", hoje) == date(2026, 12, 20)
    assert data_limite("05/01", hoje) == date(2027, 1, 5)  # já passou: ano que vem
    assert data_limite("05/01/27", hoje) == date(2027, 1, 5)
    assert data_limite("31/02", hoje) is None and data_limite(None, hoje) is None
    assert periodo_padrao(None) == 7 and periodo_padrao(500) == 90 and periodo_padrao(0) == 7
    assert nome_resultado("onsite_conversion.messaging_conversation_started_7d") == (
        "conversas iniciadas"
    )
    assert nome_resultado(None) == "não definido"


# --- LLM estruturado ---


class Formato(BaseModel):
    valor: int


class FakeParse:
    def __init__(self, respostas):
        self.respostas, self.chamadas = list(respostas), []

    async def parse(self, **kw):
        self.chamadas.append(kw)
        r = self.respostas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def resp(parsed=None, stop="end_turn"):
    return SimpleNamespace(parsed_output=parsed, stop_reason=stop, stop_details=None)


def claude(respostas):
    fake = FakeParse(respostas)
    cliente = SimpleNamespace(beta=SimpleNamespace(messages=fake))
    return ClaudeMensagens(cliente, "modelo-principal", "medium", {"betas": ["x"]},
                           modelo_rapido="modelo-rapido", effort_rapido="low"), fake  # fmt: skip


async def test_estruturar_usa_modelo_rapido_e_formato():
    llm, fake = claude([resp(Formato(valor=3))])
    r = await llm.estruturar([{"role": "user", "content": "oi"}], Formato, system="s", rapido=True)
    assert r == Formato(valor=3)
    kw = fake.chamadas[0]
    assert kw["model"] == "modelo-rapido" and kw["output_config"] == {"effort": "low"}
    assert kw["output_format"] is formato_enviado(Formato)
    assert kw["system"] == "s" and kw["betas"] == ["x"]


def test_formulario_vai_com_todos_os_campos_obrigatorios():
    """A saída estruturada recusa schemas com muitos campos opcionais ("Schema is too
    complex"): o Pedido passou de 14 para 17 opcionais na fase E e parou em produção."""
    from agente_trafego.grafos.comando.pedido import Pedido

    schema = formato_enviado(Pedido).model_json_schema()
    assert set(schema["required"]) == set(schema["properties"]) == set(Pedido.model_fields)
    assert schema["properties"]["acao"].get("description")


async def test_resposta_volta_para_o_formulario_original():
    from agente_trafego.grafos.comando.pedido import Pedido, TipoPedido

    Enviado = formato_enviado(Pedido)
    cheio = Enviado(**{n: None for n in Pedido.model_fields} | {"tipo": "alterar", "conta": "c1",
                                                                "do_cliente": False})  # fmt: skip
    llm, _ = claude([resp(cheio)])
    p = await llm.estruturar([], Pedido)
    assert type(p) is Pedido and p.tipo == TipoPedido.ALTERAR and p.conta == "c1"


async def test_estruturar_repete_quando_nao_valida_e_depois_desiste():
    llm, fake = claude([resp(None, "max_tokens"), resp(Formato(valor=1))])
    assert (await llm.estruturar([], Formato)).valor == 1
    assert "não passou na validação" in fake.chamadas[1]["messages"][-1]["content"]
    assert fake.chamadas[1]["model"] == "modelo-principal"

    llm, _ = claude([resp(None)] * 3)
    with pytest.raises(FormatoInvalido):
        await llm.estruturar([], Formato)


async def test_estruturar_recusa():
    llm, _ = claude([resp(None, "refusal")])
    with pytest.raises(LLMRecusou):
        await llm.estruturar([], Formato)


# --- WhatsApp: botões, respostas de botão, áudio ---


def _payload(m):
    return {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages",
            "value": {"metadata": {"phone_number_id": "PN"}, "messages": [m]}}]}]}  # fmt: skip


def test_payload_botao_e_audio():
    botao = {"id": "w1", "from": "55", "type": "interactive",
             "interactive": {"type": "button_reply", "button_reply": {"id": "confirmar",
                                                                       "title": "Confirmar"}}}  # fmt: skip
    audio = {"id": "w2", "from": "55", "type": "audio", "audio": {"id": "MID", "mime_type": "x"}}
    [b] = extrair_mensagens(_payload(botao))
    [a] = extrair_mensagens(_payload(audio))
    assert (b.tipo, b.texto) == ("interactive", "confirmar")
    assert (a.tipo, a.texto, a.midia_id) == ("audio", None, "MID")


def _cliente_http(rotas):
    pedidos = []

    def handler(request: httpx.Request):
        pedidos.append(request)
        for trecho, resposta in rotas.items():
            if trecho in str(request.url):
                return resposta(request)
        return httpx.Response(200, json={"messages": [{"id": f"wamid.{len(pedidos)}"}]})

    settings = Settings(_env_file=None, whatsapp_access_token="tk", whatsapp_phone_number_id="PN")
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return WhatsAppCloudAPI(settings, http), pedidos


async def test_enviar_botoes_corta_titulo_e_limita_a_tres():
    wa, pedidos = _cliente_http({})
    texto = "x" * 1500  # passa do limite do corpo de mensagem com botões
    botoes = [("a", "Primeira opção muito longa"), ("b", "B"), ("c", "C"), ("d", "D")]
    ids = await wa.enviar_botoes("5511", texto, botoes)
    assert len(ids) == 2  # o começo vai em texto comum, o fim com os botões
    corpo = json.loads(pedidos[-1].content)
    assert corpo["type"] == "interactive"
    titulos = [b["reply"]["title"] for b in corpo["interactive"]["action"]["buttons"]]
    assert titulos == ["Primeira opção muito", "B", "C"]
    assert pedidos[0].headers["Authorization"] == "Bearer tk"


async def test_baixar_midia():
    wa, _ = _cliente_http({
        "/MID": lambda r: httpx.Response(200, json={"url": "https://midia/arquivo",
                                                     "mime_type": "audio/ogg"}),
        "midia/arquivo": lambda r: httpx.Response(200, content=b"OGG"),
    })  # fmt: skip
    assert await wa.baixar_midia("MID") == (b"OGG", "audio/ogg")


# --- transcrição ---


class FakeS3:
    def __init__(self):
        self.objetos = {}

    def put_object(self, Bucket, Key, Body):
        self.objetos[Key] = Body

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objetos[Key])}

    def delete_object(self, Bucket, Key):
        self.objetos.pop(Key, None)


class FakeTranscribe:
    def __init__(self, s3, status="COMPLETED"):
        self.s3, self.status, self.jobs, self.apagados = s3, status, [], []

    def start_transcription_job(self, **kw):
        self.jobs.append(kw)
        corpo = {"results": {"transcripts": [{"transcript": "como tá a conta da loja"}]}}
        self.s3.objetos[kw["OutputKey"]] = json.dumps(corpo).encode()

    def delete_transcription_job(self, TranscriptionJobName):
        self.apagados.append(TranscriptionJobName)

    def get_transcription_job(self, TranscriptionJobName):
        return {"TranscriptionJob": {"TranscriptionJobStatus": self.status,
                                     "FailureReason": "x"}}  # fmt: skip


async def test_transcreve_em_portugues_pelo_s3():
    s3 = FakeS3()
    tr = FakeTranscribe(s3)
    t = TranscribeAWS(Settings(_env_file=None, transcricao_bucket="bk"), s3=s3, transcribe=tr)
    assert await t.transcrever(b"OGG", "audio/ogg; codecs=opus") == "como tá a conta da loja"
    job = tr.jobs[0]
    assert job["LanguageCode"] == "pt-BR" and job["MediaFormat"] == "ogg"
    assert job["Media"]["MediaFileUri"].startswith("s3://bk/audios/whatsapp/")
    # áudio e texto apagados assim que o texto é lido
    assert s3.objetos == {} and tr.apagados == [job["TranscriptionJobName"]]


async def test_audio_longo_nao_vai_para_a_aws():
    s3 = FakeS3()
    tr = FakeTranscribe(s3)
    t = TranscribeAWS(Settings(_env_file=None, transcricao_bucket="bk"), s3=s3, transcribe=tr)
    with pytest.raises(AudioLongo):
        await t.transcrever(b"x" * (TAMANHO_MAXIMO + 1), "audio/ogg")
    assert tr.jobs == [] and s3.objetos == {}


async def test_transcricao_que_falha_devolve_none():
    s3 = FakeS3()
    t = TranscribeAWS(Settings(_env_file=None, transcricao_bucket="bk"), s3=s3,
                      transcribe=FakeTranscribe(s3, status="FAILED"))  # fmt: skip
    assert await t.transcrever(b"x", "audio/ogg") is None
    assert s3.objetos == {}


async def test_sem_provedor_nao_transcreve():
    get_transcritor.cache_clear()
    t = get_transcritor()
    assert isinstance(t, SemTranscricao) and not t.disponivel
    assert await t.transcrever(b"x", "audio/ogg") is None


def test_copiloto_tira_emojis_sem_quebrar_negrito():
    from agente_trafego.grafos.comando.copiloto import limpar

    assert limpar("*📊 Performance da semana*\nGasto *alto* e ok ✅") == (
        "*Performance da semana*\nGasto *alto* e ok"
    )
    assert limpar("*⚠️Leads desqualificados*") == "*Leads desqualificados*"


def test_copiloto_divide_em_mensagens():
    from agente_trafego.grafos.comando.copiloto import dividir

    d, c, f = "Diagnóstico " + "d" * 90, "Causas " + "c" * 90, "O que fazer."
    assert dividir(f"{d}\n---\n{c}\n\n---\n{f}") == [d, c, f]
    assert dividir("Só uma.") == ["Só uma."]
    assert len(dividir("\n---\n".join(str(i) * 100 for i in range(7)))) == 3
    longo = dividir(("a" * 2000 + "\n\n") * 3)
    assert all(len(p) <= 3500 for p in longo) and len(longo) >= 2


def test_copiloto_troca_travessao_por_virgula():
    from agente_trafego.grafos.comando.copiloto import limpar

    assert (
        limpar("A conta piorou levemente — volume caiu.")
        == "A conta piorou levemente, volume caiu."
    )
    assert limpar("Esportes – R$ 9,89 por conversa.") == "Esportes, R$ 9,89 por conversa."
    assert limpar("Ad 10 - BLACK 01 é o melhor.") == "Ad 10 - BLACK 01 é o melhor."  # nome fica


def test_limite_de_tamanho_da_resposta():
    from agente_trafego.grafos.comando.copiloto import comprida_demais

    assert comprida_demais("Conta estável, custo igual. Quer detalhar?", analise=False) == 0
    assert comprida_demais("x" * 900, analise=False) == 900
    tres = "\n---\n".join(["y" * 300] * 3)
    assert comprida_demais(tres, analise=True) == 0
    assert comprida_demais(tres, analise=False) == 900
    assert comprida_demais("\n---\n".join(["z" * 800] * 2), analise=True) == 1600


def test_abertura_solta_vai_junto_com_a_mensagem_seguinte():
    from agente_trafego.grafos.comando.copiloto import dividir

    partes = dividir("Bom, aqui está o diagnóstico:\n---\n" + "a" * 200 + "\n---\n" + "b" * 200)
    assert len(partes) == 2 and partes[0].startswith("Bom, aqui")


def test_varias_perguntas_liberam_ate_tres_mensagens():
    from agente_trafego.grafos.comando.copiloto import varias_perguntas

    assert not varias_perguntas("como tá a conta?")
    assert varias_perguntas("como tá a conta? e o pixel, tá ok?")
    assert varias_perguntas("como tá a conta\n\ntenho reunião amanhã\n\nele reclamou de lead")


# --- ciclo de ferramentas do copiloto ---


class FakeCreate:
    """Pede uma consulta em toda chamada em que pode; responde texto quando não pode."""

    def __init__(self):
        self.chamadas = []

    async def create(self, **kw):
        self.chamadas.append(kw)
        if kw.get("tool_choice") == {"type": "none"}:
            bloco = SimpleNamespace(type="text", text="resposta final")
        else:
            bloco = SimpleNamespace(type="tool_use", id=f"t{len(self.chamadas)}", name="ler",
                                    input={})  # fmt: skip
        return SimpleNamespace(content=[bloco], stop_reason="end_turn", usage=None)


def _agente():
    fake = FakeCreate()
    return ClaudeMensagens(SimpleNamespace(beta=SimpleNamespace(messages=fake)), "m", "low"), fake


async def test_ultima_rodada_responde_sem_consultar_e_sem_falar_de_limite():
    llm, fake = _agente()
    executadas = []

    async def executar(nome, entrada):
        executadas.append(nome)
        return "dados"

    r = await llm.agir([], system="s", ferramentas=[{"name": "ler"}], executar=executar,
                       max_rodadas=3)  # fmt: skip
    assert r.texto == "resposta final" and len(executadas) == 3 and len(fake.chamadas) == 4
    assert [c.get("tool_choice") for c in fake.chamadas] == [None, None, None, {"type": "none"}]
    assert "imite" not in str(fake.chamadas[-1]["messages"])


async def test_revisao_sem_consulta_nao_consulta_nada():
    llm, fake = _agente()

    async def executar(nome, entrada):
        raise AssertionError("não deveria consultar")

    r = await llm.agir([], system="s", ferramentas=[{"name": "ler"}], executar=executar,
                       max_rodadas=0)  # fmt: skip
    assert r.texto == "resposta final" and fake.chamadas[0]["tool_choice"] == {"type": "none"}
