from datetime import timedelta
from decimal import Decimal

from fabrica import AGORA, D, anuncio, campanha, conjunto, dados, dias, regras

from agente_trafego.decisao.acoes import excesso_sobre_o_alvo, planejar_acoes, portador_da_verba
from agente_trafego.decisao.classificacao import (
    Estado,
    classificar_anuncio,
    classificar_conta,
    ticket_medio,
)
from agente_trafego.decisao.politica import Acao, TipoAcao, violacoes
from agente_trafego.decisao.tipos import EstadoConta

R = regras()  # alvo 10, gasto mínimo 25
HOJE = dados([], []).hoje

# Perfis de anúncio (21 dias): gasto e conversões por dia.
VENCEDOR = {"gasto": 20, "conversoes": 4}  # CPA 5
PERDEDOR = {"gasto": 20, "conversoes": 0}
PROMISSOR = {"gasto": 10, "conversoes": 1}  # CPA 10 = alvo
SEM_DADOS = {"gasto": 1, "conversoes": 0}


def classe(**perfil):
    return classificar_anuncio("a1", dias(**perfil), R, HOJE).estado


def test_estados_basicos():
    assert classe(**SEM_DADOS) == Estado.SEM_DADOS
    assert classe(**PERDEDOR) == Estado.PERDEDOR
    assert classe(**VENCEDOR) == Estado.VENCEDOR
    assert classe(**PROMISSOR) == Estado.PROMISSOR


def ultimos3(normal, recente):
    return lambda i: recente if i >= 18 else normal


def test_cansando_pelo_criterio_da_meta_custo_2x_o_historico():
    # Histórico: CPA 5. Últimos 3 dias: 1 conversão por R$ 20 (CPA 20 = 4x).
    c = classificar_anuncio("a1", dias(gasto=20, conversoes=ultimos3(4, 1)), R, HOJE)
    assert c.estado == Estado.CANSANDO
    j = c.justificativa
    assert j["foi_bom_14d"] and j["cpa_3d_sobre_historico"] == 4.0 and j["cpa_historico_14d"] == 5
    # Gastou o bastante e não converteu: cansado, sem razão numérica.
    zero = classificar_anuncio("a1", dias(gasto=20, conversoes=ultimos3(4, 0)), R, HOJE)
    assert zero.estado == Estado.CANSANDO and zero.justificativa["cpa_3d_sobre_historico"] is None


def test_entre_1x_e_2x_e_limitado_nao_cansado():
    # CPA 3 dias = 6,67, histórico 5: 1,33x. A Meta chama de limitado; o motor só informa.
    c = classificar_anuncio("a1", dias(gasto=20, conversoes=ultimos3(4, 3)), R, HOJE)
    assert c.estado == Estado.VENCEDOR and c.justificativa["limitado"]


def test_gasto_pequeno_nos_3_dias_nao_basta_para_julgar_cansaco():
    # R$ 2 por dia sem conversão: 6 < 2 x CPA histórico 5. Pode ser só ruído.
    perfil = {"gasto": ultimos3(20, 2), "conversoes": ultimos3(4, 0)}
    c = classificar_anuncio("a1", dias(**perfil), R, HOJE)
    assert c.estado != Estado.CANSANDO and not c.justificativa["cansando"]


def test_multiplo_e_configuravel():
    perfil = {"gasto": 20, "conversoes": ultimos3(4, 1)}  # 4x
    assert classe(**perfil) == Estado.CANSANDO
    exigente = regras(multiplo_cpa_fadiga=D(5))
    assert classificar_anuncio("a1", dias(**perfil), exigente, HOJE).estado != Estado.CANSANDO


def test_roas():
    r = regras(metrica_principal="roas", alvo_cpa=None, alvo_roas=D(3),
               gasto_minimo_para_julgar=D(25))  # fmt: skip
    bom = classificar_anuncio("a1", dias(gasto=20, conversoes=2, receita=200), r, HOJE)
    ruim = classificar_anuncio("a1", dias(gasto=20, conversoes=1, receita=10), r, HOJE)
    assert bom.estado == Estado.VENCEDOR and ruim.estado == Estado.PERDEDOR
    d = dados([anuncio()], dias(gasto=20, conversoes=2, receita=200))
    assert ticket_medio(d) == D(100)
    assert classificar_conta(d, r)["a1"].estado == Estado.VENCEDOR
    assert ticket_medio(dados([], dias(receita=0))) is None


def test_classificar_conta_ignora_arquivados_e_sem_gasto():
    linhas = dias("a1", **VENCEDOR) + dias("a2", **PERDEDOR) + dias("a3", gasto=0, conversoes=0)
    d = dados([anuncio("a1"), anuncio("a2", arquivado=True), anuncio("a3")], linhas)
    assert set(classificar_conta(d, R)) == {"a1"}


# --- política ---


def _politica(objeto, acao, **kw):
    return violacoes(acao, dados([objeto], [], **kw), R)


def test_politica_pausa_e_pedido():
    a = anuncio(em_aprendizado=True)
    assert _politica(a, Acao(TipoAcao.PAUSAR, "a1", "x")) == []  # pausa pode em aprendizado
    assert _politica(a, Acao(TipoAcao.PEDIDO_CRIATIVO, "a1", "x")) == []
    assert _politica(anuncio(ativo=False), Acao(TipoAcao.PAUSAR, "a1", "x")) == [
        "objeto já não está ativo"
    ]
    assert _politica(a, Acao(TipoAcao.PAUSAR, "zz", "x")) == ["objeto desconhecido"]


def test_politica_conta_inativa_bloqueia_tudo():
    inativa = EstadoConta(ativa=True, gasto_mes=D(0), dias_restantes_mes=10,
                          problema_pagamento=True)  # fmt: skip
    erros = _politica(anuncio(), Acao(TipoAcao.PAUSAR, "a1", "x"), estado=inativa)
    assert any(e.startswith("6:") for e in erros)


CEM = D(100)


def ajuste(novo, atual=CEM):
    return Acao(TipoAcao.AJUSTAR_ORCAMENTO, "s1", "x", valor_atual=atual, valor_novo=novo)


def test_politica_orcamento():
    s = conjunto(orcamento=D(100))
    assert _politica(s, ajuste(D(120))) == []
    assert any(e.startswith("3:") for e in _politica(s, ajuste(D("120.01"))))
    assert any(e.startswith("3:") for e in _politica(s, ajuste(D("69.99"))))
    base_antiga = conjunto(orcamento=D(100), orcamento_24h_atras=D(90))
    assert any(e.startswith("3:") for e in _politica(base_antiga, ajuste(D(110))))
    assert any(e.startswith("1:") for e in _politica(conjunto(orcamento=D(450)),
                                                       ajuste(D(520), D(450))))  # fmt: skip
    assert any(e.startswith("4:") for e in _politica(conjunto(orcamento=D(100),
                                                              em_aprendizado=True),
                                                     ajuste(D(110))))  # fmt: skip
    recente = conjunto(orcamento=D(100), ultimo_ajuste=AGORA - timedelta(hours=5))
    assert any(e.startswith("5:") for e in _politica(recente, ajuste(D(110))))
    caro = EstadoConta(ativa=True, gasto_mes=D(99000), dias_restantes_mes=20)
    assert any(e.startswith("2:") for e in _politica(s, ajuste(D(110)), estado=caro))
    assert _politica(s, ajuste(D(80)), estado=caro) == []  # reduzir sempre cabe no teto mensal
    for invalido in (110.0, D("110.001"), D(0), D(-5)):
        assert _politica(s, ajuste(invalido))[0].startswith("7:")
    assert _politica(conjunto(), ajuste(D(110))) == [
        "objeto não tem orçamento próprio (a verba está no pai)"
    ]
    assert "valor atual da ação não confere com o orçamento atual" in _politica(
        s, ajuste(D(110), atual=D(90))
    )


# --- ações ---


def plano_de(objetos, linhas, r=R, **kw):
    d = dados(objetos, linhas, **kw)
    return d, planejar_acoes(d, classificar_conta(d, r), r)


def tipos(plano):
    return sorted((a.tipo.value, a.objeto_id) for a in plano.acoes)


def test_perdedor_e_pausado_mas_conjunto_fica_se_ha_outros():
    # O vencedor ao lado segura a conta no alvo e não escala antes de o perdedor sair.
    objs = [campanha(), conjunto(orcamento=D(30)), anuncio("a1"), anuncio("a2")]
    _, p = plano_de(objs, dias("a1", **PERDEDOR) + dias("a2", gasto=20, conversoes=6))
    assert tipos(p) == [("pausar", "a1")]


def test_todos_perdedores_pausa_o_conjunto_e_pede_criativo():
    objs = [campanha(), conjunto(orcamento=D(30)), anuncio("a1"), anuncio("a2")]
    _, p = plano_de(objs, dias("a1", **PERDEDOR) + dias("a2", **PERDEDOR))
    assert tipos(p) == [("pausar", "s1"), ("pedido_criativo", "s1")]


def test_vencedor_com_verba_esgotando_ganha_aumento_limitado():
    objs = [campanha(), conjunto(orcamento=D(20)), anuncio("a1")]
    _, p = plano_de(objs, dias("a1", **VENCEDOR))
    [a] = p.acoes
    assert (a.tipo, a.objeto_id, a.valor_novo) == (TipoAcao.AJUSTAR_ORCAMENTO, "s1", D(24))


def test_vencedor_em_cbo_aumenta_a_campanha_e_respeita_teto():
    objs = [campanha(orcamento=D(20)), conjunto(), anuncio("a1")]
    _, p = plano_de(objs, dias("a1", **VENCEDOR), r=regras(teto_orcamento_diario=D(22)))
    [a] = p.acoes
    assert (a.objeto_id, a.valor_novo) == ("c1", D(22))


def test_vencedor_nao_escala_com_perdedor_no_conjunto_nem_com_verba_sobrando():
    objs = [campanha(), conjunto(orcamento=D(40)), anuncio("a1"), anuncio("a2")]
    _, p = plano_de(objs, dias("a1", **VENCEDOR) + dias("a2", **PERDEDOR))
    assert tipos(p) == [("pausar", "a2")]
    _, p = plano_de([campanha(), conjunto(orcamento=D(100)), anuncio("a1")],
                    dias("a1", **VENCEDOR))  # fmt: skip
    assert p.acoes == []


def test_vencedor_em_aprendizado_fica_bloqueado_com_motivo():
    objs = [campanha(), conjunto(orcamento=D(20), em_aprendizado=True), anuncio("a1")]
    _, p = plano_de(objs, dias("a1", **VENCEDOR))
    assert p.acoes == [] and "4: objeto em fase de aprendizado" in p.bloqueadas[0][1]


def test_cansando_gera_pedido_e_observacao_quando_ha_vencedor_ao_lado():
    cansado = dias("a1", gasto=20, conversoes=ultimos3(4, 1))
    objs = [campanha(), conjunto(orcamento=D(100)), anuncio("a1"), anuncio("a2")]
    _, p = plano_de(objs, cansado + dias("a2", **VENCEDOR))
    assert ("pedido_criativo", "a1") in tipos(p)
    assert p.observacoes and p.observacoes[0].startswith("a1")


def test_conta_acima_do_alvo_reduz_na_proporcao_quem_nao_tem_vencedor():
    objs = [campanha(), conjunto("s1", orcamento=D(100)), anuncio("a1", "s1"),
            conjunto("s2", orcamento=D(100)), anuncio("a2", "s2")]  # fmt: skip
    # CPA 12 (20% acima do alvo) todos os dias, nenhum vencedor: corta 20%, não 30%.
    linhas = dias("a1", "s1", gasto=24, conversoes=2) + dias("a2", "s2", gasto=24, conversoes=2)
    d, p = plano_de(objs, linhas)
    assert excesso_sobre_o_alvo(d, R) == D("0.2")
    reducoes = {a.objeto_id: a.valor_novo for a in p.acoes if a.tipo == TipoAcao.AJUSTAR_ORCAMENTO}
    assert reducoes == {"s1": D(80), "s2": D(80)}


def test_excesso_nao_conta_se_um_dia_bateu_o_alvo_ou_faltam_dias():
    d = dados([], dias(gasto=lambda i: 5 if i == 20 else 30, conversoes=1))
    assert excesso_sobre_o_alvo(d, R) is None
    assert excesso_sobre_o_alvo(dados([], dias(n=2, gasto=30)), R) is None
    assert excesso_sobre_o_alvo(dados([], dias(gasto=30, conversoes=0)), R) == D(1)
    r_roas = regras(metrica_principal="roas", alvo_roas=D(4))
    assert excesso_sobre_o_alvo(dados([], dias(gasto=10, receita=20)), r_roas) == D(1)
    assert excesso_sobre_o_alvo(dados([], dias(gasto=10, receita=50)), r_roas) is None


def test_portador_da_verba():
    d = dados([campanha(orcamento=D(50)), conjunto(), conjunto("s2", orcamento=D(9))], [])
    assert portador_da_verba(d, "s1").id == "c1"
    assert portador_da_verba(d, "s2").id == "s2"
    assert portador_da_verba(d, "zz") is None
    sem = dados([campanha(), conjunto()], [])
    assert portador_da_verba(sem, "s1") is None


def test_decimal_continua_decimal():
    objs = [campanha(), conjunto(orcamento=D("33.33")), anuncio("a1")]
    _, p = plano_de(objs, dias("a1", gasto=33, conversoes=7))
    assert all(isinstance(a.valor_novo, Decimal) for a in p.acoes if a.valor_novo is not None)
