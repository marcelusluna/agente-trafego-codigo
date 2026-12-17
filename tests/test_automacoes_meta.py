import json

from agente_trafego.integracoes.meta import automacoes
from agente_trafego.integracoes.meta.cliente import ErroMeta, MetaAPI


def test_todos_os_recursos_saem_desligados():
    p = automacoes.parametros()
    spec = p["degrees_of_freedom_spec"]["creative_features_spec"]
    assert set(spec) == set(automacoes.DESLIGAR)
    assert all(v["enroll_status"] == "OPT_OUT" for v in spec.values())
    assert spec["product_extensions"]["action_metadata"] == {"type": "MANUAL"}
    assert p["contextual_multi_ads"] == {"enroll_status": "OPT_OUT"}
    assert "standard_enhancements" not in spec  # pacote antigo, a Meta recusa


def test_ligadas_le_o_que_a_meta_devolveu():
    criativo = {"degrees_of_freedom_spec": {"creative_features_spec": {
        "music_generation": {"enroll_status": "OPT_IN"},
        "image_touchups": {"enroll_status": "OPT_OUT"}}},
        "contextual_multi_ads": {"enroll_status": "OPT_IN"}}  # fmt: skip
    assert automacoes.ligadas(criativo) == ["anúncios de vários anunciantes", "música automática"]
    assert automacoes.ligadas({}) == []


def test_recurso_recusado_pela_meta_sai_e_tenta_de_novo():
    chamadas = []

    def escrever(caminho, params, files=None):
        chamadas.append(params)
        spec = json.loads(params["degrees_of_freedom_spec"])["creative_features_spec"]
        if "video_highlights" in spec:
            raise ErroMeta("Invalid parameter: video_highlights is not eligible", codigo=100)
        return {"id": "cr9"}

    cliente = MetaAPI.__new__(MetaAPI)
    cliente._escrever = escrever
    assert cliente._criar_criativo("1", "Ad", {"page_id": "p"}) == "cr9"
    assert len(chamadas) == 2
    assert "music_generation" in json.loads(chamadas[1]["degrees_of_freedom_spec"])[
        "creative_features_spec"]  # fmt: skip


def test_outro_erro_da_meta_nao_e_repetido():
    chamadas = []

    def escrever(caminho, params, files=None):
        chamadas.append(1)
        raise ErroMeta("Invalid OAuth access token", codigo=190)

    cliente = MetaAPI.__new__(MetaAPI)
    cliente._escrever = escrever
    try:
        cliente._criar_criativo("1", "Ad", {"page_id": "p"})
    except ErroMeta:
        pass
    assert chamadas == [1]
