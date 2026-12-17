from zoneinfo import ZoneInfo

from agente_trafego.fuso import fuso


def test_nome_antigo_e_desconhecido():
    assert fuso("Brazil/East").key == "Brazil/East"  # tzdata reconhece o nome antigo
    assert fuso("Lua/Base_Alfa") == ZoneInfo("America/Sao_Paulo")
    assert fuso(None) == ZoneInfo("America/Sao_Paulo")
