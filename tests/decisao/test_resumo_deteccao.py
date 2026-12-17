from datetime import timedelta

from fabrica import HOJE, D, anuncio, campanha, conjunto, dados, dias

from agente_trafego.decisao.tipos import EstadoConta, RestricaoGestor
from agente_trafego.resumo.deteccao import Item, detectar, ordenar
from agente_trafego.resumo.texto import mensagens, resultado_da_acao


def _detectar(d, **kw):
    return detectar(d, conta_id="k1", conta_nome="Cliente X", **kw)


def _tipos(itens):
    return [i.tipo for i in itens]


def _piora(i, inicio=28, ruim=40, bom=10):
    return ruim if i >= inicio else bom


def test_custo_alto_aponta_o_anuncio_que_puxa_e_oferece_pausar():
    objs = [campanha(), conjunto(), anuncio("a1"), anuncio("a2")]
    linhas = (dias("a1", n=31, gasto=lambda i: _piora(i), conversoes=lambda i: 0 if i >= 28 else 1)
              + dias("a2", n=31, gasto=10, conversoes=1))  # fmt: skip
    itens = _detectar(dados(objs, linhas))
    custo = next(i for i in itens if i.tipo == "custo_alto")
    assert "R$ 50,00 nos últimos 3 dias" in custo.texto and "R$ 10,00 nas 4 semanas" in custo.texto
    assert (
        'O anúncio "Anúncio a1" levou 80% do gasto' in custo.texto and "Pausar ele?" in custo.texto
    )
    assert custo.acao == {"acao": "pausar", "objeto": {"id": "a1", "nome": "Anúncio a1",
                                                       "tipo": "anuncio"}}  # fmt: skip
    assert custo.em_jogo == D(40)  # (150 - 3 x 10) / 3
    assert "cansando" not in _tipos(itens)  # o mesmo anúncio não aparece duas vezes


def test_unico_anuncio_do_conjunto_nao_vira_pausa():
    objs = [campanha(), conjunto(), anuncio("a1")]
    linhas = dias("a1", n=31, gasto=lambda i: _piora(i), conversoes=lambda i: 0 if i >= 28 else 1)
    custo = next(i for i in _detectar(dados(objs, linhas)) if i.tipo == "custo_alto")
    assert custo.acao is None and "único ativo do conjunto" in custo.texto


def test_meta_de_custo_vira_a_regua():
    objs = [campanha(), conjunto(), anuncio("a1"), anuncio("a2")]
    linhas = dias("a1", n=31, gasto=20, conversoes=1) + dias("a2", n=31, gasto=20, conversoes=1)
    assert "custo_alto" not in _tipos(_detectar(dados(objs, linhas)))
    custo = next(
        i for i in _detectar(dados(objs, linhas), alvo_cpa=D(10)) if i.tipo == "custo_alto"
    )
    assert "contra a meta de R$ 10,00" in custo.texto


def test_conta_sem_historico_nao_julga_custo():
    objs = [campanha(), conjunto(), anuncio("a1")]
    linhas = dias("a1", n=5, gasto=50, conversoes=0)
    assert _detectar(dados(objs, linhas)) == []


def test_pagamento_vem_na_frente():
    objs = [campanha(), conjunto(), anuncio("a1")]
    estado = EstadoConta(ativa=True, gasto_mes=D(0), dias_restantes_mes=21,
                         problema_pagamento=True)  # fmt: skip
    itens = _detectar(dados(objs, dias("a1", n=10, gasto=30), estado=estado))
    assert _tipos(ordenar(itens, set()))[0] == "pagamento"


def test_conjunto_que_parou_de_entregar():
    objs = [campanha(), conjunto(orcamento=D(50)), anuncio("a1")]
    linhas = dias("a1", n=8, fim=HOJE - timedelta(days=2), gasto=20, conversoes=2)
    parou = next(i for i in _detectar(dados(objs, linhas)) if i.tipo == "parou")
    assert 'conjunto "Conjunto s1" não gastou nada ontem' in parou.texto
    assert "R$ 20,00 por dia" in parou.texto


def test_reprovado_que_vinha_entregando():
    objs = [campanha(), conjunto(), anuncio("a1"), anuncio("a9", ativo=False)]
    linhas = dias("a1", n=10, gasto=10) + dias("a9", n=10, fim=HOJE - timedelta(days=2), gasto=7)
    itens = _detectar(
        dados(objs, linhas), reprovados=[("a9", "Anúncio a9", []), ("zz", "Nunca rodou", [])]
    )
    reprovados = [i for i in itens if i.tipo == "reprovado"]
    assert len(reprovados) == 1 and "Anúncio a9" in reprovados[0].texto


def test_anuncio_cansando():
    objs = [campanha(), conjunto(), anuncio("a1"), anuncio("a2")]
    linhas = (dias("a1", n=31, gasto=100, conversoes=10)
              + dias("a2", n=31, gasto=10, conversoes=lambda i: 0 if i >= 28 else 1))  # fmt: skip
    itens = _detectar(dados(objs, linhas))
    assert _tipos(itens) == ["cansando"]
    assert '"Anúncio a2" (R$ 10,00 para zero resultados)' in itens[0].texto


def test_protegido_pelo_gestor_nao_entra_no_resumo():
    objs = [campanha(), conjunto(), anuncio("a1"), anuncio("a2")]
    linhas = (dias("a1", n=31, gasto=100, conversoes=10)
              + dias("a2", n=31, gasto=10, conversoes=lambda i: 0 if i >= 28 else 1))  # fmt: skip
    # proteger o conjunto protege os anúncios dentro dele
    protegido = (RestricaoGestor(objeto_id="s1", motivo="teste do cliente"),)
    assert _detectar(dados(objs, linhas, restricoes=protegido)) == []
    # discordância de uma sugestão não é proteção: o ponto continua
    discorda = (RestricaoGestor(objeto_id="a2", motivo="x", tipo_acao="pausar"),)
    assert _tipos(_detectar(dados(objs, linhas, restricoes=discorda))) == ["cansando"]


def test_cansados_da_mesma_conta_viram_um_ponto_e_barato_nao_alarma():
    objs = [campanha(), conjunto(), anuncio("a1"), anuncio("a2"), anuncio("a3"), anuncio("a4")]
    linhas = (dias("a1", n=31, gasto=100, conversoes=10)
              + dias("a2", n=31, gasto=lambda i: 30 if i >= 28 else 10, conversoes=1)
              + dias("a3", n=31, gasto=lambda i: 40 if i >= 28 else 10, conversoes=1)
              # dobrou, mas segue bem abaixo da média da conta (R$ 10): não é alarme
              + dias("a4", n=31, gasto=lambda i: 9 if i >= 28 else 4, conversoes=2))  # fmt: skip
    itens = [i for i in _detectar(dados(objs, linhas)) if i.tipo == "cansando"]
    assert len(itens) == 1 and itens[0].objetos == ["a2", "a3"]
    assert "2 anúncios estão cansando" in itens[0].texto and "Anúncio a4" not in itens[0].texto


def test_ordenar_tira_vistos_e_limita_a_3():
    itens = [Item(f"t:{n}", "t", "k", "C", "x", D(n)) for n in range(5)]
    assert [i.chave for i in ordenar(itens, {"t:4"})] == ["t:3", "t:2", "t:1"]


def test_mensagens_um_item_por_mensagem_com_botoes():
    itens = [{"chave": "a", "texto": "Item A", "acao": {"acao": "pausar"}},
             {"chave": "b", "texto": "Item B", "acao": None}]  # fmt: skip
    partes = mensagens("Ana", itens, 4, "Do que você fez: algo.")
    assert len(partes) == 2
    assert partes[0][0].startswith("Bom dia, Ana. 2 pontos pedem atenção hoje.\n\nItem A")
    assert [b.titulo for b in partes[0][1]] == ["Pausar", "Já estou vendo"]
    assert [b.titulo for b in partes[1][1]] == ["Já estou vendo"]
    assert partes[1][0].endswith("Do que você fez: algo.")
    for texto, _ in partes:
        assert "—" not in texto and "---" not in texto
    calmo = mensagens("Ana", [], 4, None)
    assert calmo == [("Bom dia, Ana. Suas 4 contas ativas estão dentro do normal hoje.", [])]


def test_resultado_da_pausa():
    objs = [campanha(), conjunto(), anuncio("a1", ativo=False), anuncio("a2")]
    quando = HOJE - timedelta(days=4)
    linhas = (dias("a1", n=7, fim=quando - timedelta(days=1), gasto=30, conversoes=0)
              + dias("a2", n=11, gasto=10, conversoes=1))  # fmt: skip
    acao = {"acao": "pausar", "objeto": {"id": "a1", "nome": "Anúncio a1", "tipo": "anuncio"}}
    texto = resultado_da_acao(dados(objs, linhas), acao, quando)
    assert "pausado em" in texto and "gastava R$ 30,00 por dia" in texto
    assert "de R$ 40,00 para R$ 10,00" in texto
    assert resultado_da_acao(dados(objs, linhas), acao, HOJE - timedelta(days=1)) is None


# --- saúde da conta ---


def _parada(**kw):
    return EstadoConta(ativa=False, gasto_mes=D(0), dias_restantes_mes=21, **kw)


def test_saldo_pre_pago_acabando_entra_com_dias_e_recarga():
    objs = [campanha(), conjunto(), anuncio("a1")]
    saude = {"pre_paga": True, "saldo": "150.00"}
    itens = _detectar(dados(objs, dias("a1", n=10, gasto=60)), saude=saude)
    saldo = next(i for i in itens if i.tipo == "saldo")
    assert "saldo pré-pago está em R$ 150,00, dá para uns 2 dias" in saldo.texto
    assert "R$ 60,00 por dia" in saldo.texto and "recarregar hoje" in saldo.texto
    assert saldo.chave == "saldo:k1"


def test_saldo_folgado_ou_conta_de_cartao_nao_alarma():
    objs = [campanha(), conjunto(), anuncio("a1")]
    linhas = dias("a1", n=10, gasto=60)
    assert "saldo" not in _tipos(_detectar(dados(objs, linhas),
                                           saude={"pre_paga": True, "saldo": "900.00"}))  # fmt: skip
    assert "saldo" not in _tipos(_detectar(dados(objs, linhas),
                                           saude={"pre_paga": False, "saldo": None}))  # fmt: skip


def test_saldo_zerado_pesa_mais_que_anuncio_cansado():
    objs = [campanha(), conjunto(), anuncio("a1")]
    itens = _detectar(dados(objs, dias("a1", n=10, gasto=60)),
                      saude={"pre_paga": True, "saldo": "0"})  # fmt: skip
    saldo = next(i for i in itens if i.tipo == "saldo")
    assert "saldo pré-pago acabou" in saldo.texto and saldo.em_jogo == D(300)


def test_limite_de_gasto_perto_do_fim():
    objs = [campanha(), conjunto(), anuncio("a1")]
    saude = {"pre_paga": False, "limite": "5000.00", "gasto_no_limite": "4600.00"}
    limite = next(i for i in _detectar(dados(objs, dias("a1", n=10, gasto=100)), saude=saude)
                  if i.tipo == "limite")  # fmt: skip
    assert "já usou R$ 4.600,00 dos R$ 5.000,00 do limite" in limite.texto
    assert "acaba em uns 4 dias" in limite.texto and "Configurações de pagamento" in limite.texto


def test_limite_longe_ou_sem_limite_nao_alarma():
    objs = [campanha(), conjunto(), anuncio("a1")]
    linhas = dias("a1", n=10, gasto=100)
    longe = {"limite": "5000.00", "gasto_no_limite": "1000.00"}
    assert "limite" not in _tipos(_detectar(dados(objs, linhas), saude=longe))
    assert "limite" not in _tipos(_detectar(dados(objs, linhas), saude={"limite": None}))


def test_conta_bloqueada_que_vinha_gastando_vira_o_ponto_e_para_a_analise():
    objs = [campanha(), conjunto(), anuncio("a1"), anuncio("a2")]
    linhas = (dias("a1", n=31, gasto=lambda i: _piora(i), conversoes=lambda i: 0 if i >= 28 else 1)
              + dias("a2", n=31, gasto=10, conversoes=1))  # fmt: skip
    itens = _detectar(dados(objs, linhas, estado=_parada()), saude={"motivo_desativacao": 1})
    assert _tipos(itens) == ["conta_parada"]
    assert "bloqueou a conta (motivo: violação das políticas de anúncios)" in itens[0].texto
    assert "Qualidade da Conta" in itens[0].texto


def test_conta_parada_ha_mais_de_uma_semana_nao_e_novidade():
    objs = [campanha(), conjunto(), anuncio("a1")]
    linhas = dias("a1", n=10, fim=HOJE - timedelta(days=10), gasto=50)
    assert _detectar(dados(objs, linhas, estado=_parada())) == []
    assert _detectar(dados(objs, linhas, estado=_parada(problema_pagamento=True))) == []


def test_pagamento_pendente_em_conta_parada_entra_uma_vez_so():
    objs = [campanha(), conjunto(), anuncio("a1")]
    itens = _detectar(dados(objs, dias("a1", n=10, gasto=50),
                            estado=_parada(problema_pagamento=True)))  # fmt: skip
    assert _tipos(itens) == ["pagamento"]


def test_reprovado_traz_categoria_e_dica():
    objs = [campanha(), conjunto(), anuncio("a1"), anuncio("a9", ativo=False)]
    linhas = dias("a1", n=10, gasto=10) + dias("a9", n=10, fim=HOJE - timedelta(days=2), gasto=7)
    motivos = [{"categoria": "Saúde e bem-estar", "texto": "Parece que seu anúncio..."}]
    item = next(i for i in _detectar(dados(objs, linhas), reprovados=[("a9", "Anúncio a9", motivos)])
                if i.tipo == "reprovado")  # fmt: skip
    assert 'reprovado pela Meta por "Saúde e bem-estar"' in item.texto
    assert "promessa de resultado" in item.texto and "subo pausado" in item.texto
