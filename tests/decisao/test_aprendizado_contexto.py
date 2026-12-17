from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from fabrica import AGORA, D, regras
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from agente_trafego.conhecimento import Item
from agente_trafego.decisao.tipos import RestricaoGestor
from agente_trafego.memoria.aprendizado import aplicar, propor_ajustes, restricoes_vigentes
from agente_trafego.memoria.contexto import montar_contexto
from agente_trafego.memoria.ficha import FichaCliente, LinhaEditorial


@dataclass
class Fato:
    tipo: str
    texto: str
    objeto_externo_id: str | None = None
    valido_ate: datetime | None = None
    ativo: bool = True
    criado_em: datetime = AGORA


@dataclass
class Opiniao:
    tipo_sugestao: str
    decisao: str
    motivo: str
    objeto_externo_id: str | None = None
    criado_em: datetime = AGORA


@dataclass
class Venda:
    data: date
    quantidade: int
    valor: Decimal | None = None
    campanha_externo_id: str | None = None


def discorda(tipo, dias_atras=1, objeto=None):
    return Opiniao(tipo, "discorda", f"motivo {dias_atras}", objeto,
                   AGORA - timedelta(days=dias_atras))  # fmt: skip


# --- restrições ---


def test_restricoes_vigentes():
    fatos = [
        Fato("protecao", "novo", "a1"),
        Fato("protecao", "vencido", "a2", valido_ate=AGORA - timedelta(hours=1)),
        Fato("protecao", "removido", "a3", ativo=False),
        Fato("protecao", "até amanhã", "a4", valido_ate=AGORA + timedelta(days=1)),
        Fato("contexto", "promoção"),
    ]
    opinioes = [discorda("pausar", 2, "a5"), discorda("pausar", 8, "a6"),
                Opiniao("pausar", "concorda", "ok", "a7"), discorda("pausar", 1)]  # fmt: skip
    assert restricoes_vigentes(fatos, opinioes, AGORA) == (
        RestricaoGestor("a1", "novo"),
        RestricaoGestor("a4", "até amanhã"),
        RestricaoGestor("a5", "motivo 2", "pausar"),
    )


# --- ajustes ---


def test_tres_discordancias_viram_proposta_e_nada_muda_sozinho():
    limites = regras()
    antes = limites.model_dump()
    duas = [discorda("pausar", d) for d in (1, 2)]
    assert propor_ajustes(duas, limites, AGORA) == []
    tres = [*duas, discorda("pausar", 3)]
    [aj] = propor_ajustes(tres, limites, AGORA)
    assert (aj.campo, aj.valor_atual, aj.valor_novo) == (
        "gasto_minimo_para_julgar",
        D(25),
        D("37.50"),
    )
    assert aj.motivos_do_gestor == ["motivo 3", "motivo 2", "motivo 1"]
    assert limites.model_dump() == antes  # propor não altera a regra
    novo = aplicar(limites, aj)
    assert novo.gasto_minimo_para_julgar == D("37.50") and limites.gasto_minimo_para_julgar == 25


def test_janela_e_regra_nova_zeram_a_contagem():
    tres = [discorda("pausar", d) for d in (1, 2, 40)]
    assert propor_ajustes(tres, regras(), AGORA) == []  # uma fora dos 30 dias
    tres = [discorda("pausar", d) for d in (1, 2, 3)]
    assert propor_ajustes(tres, regras(), AGORA, desde=AGORA - timedelta(days=2)) == []
    assert propor_ajustes(tres, regras(), AGORA, desde=AGORA - timedelta(days=60))


@pytest.mark.parametrize(
    ("tipo", "kw", "campo", "novo"),
    [
        ("aumentar_orcamento", {}, "aumento_max_24h", D("0.10")),
        ("reduzir_orcamento", {}, "tolerancia_acima_alvo", D("0.10")),
        ("pedido_criativo", {}, "multiplo_cpa_fadiga", D("2.5")),
        ("aumentar_orcamento", {"aumento_max_24h": D("0.05")}, None, None),
        ("reduzir_orcamento", {"tolerancia_acima_alvo": D("0.5")}, None, None),
        ("pedido_criativo", {"multiplo_cpa_fadiga": D("4.0")}, None, None),
        ("outra_coisa", {}, None, None),
    ],
)  # fmt: skip
def test_cada_tipo_de_sugestao(tipo, kw, campo, novo):
    ajustes = propor_ajustes([discorda(tipo, d) for d in (1, 2, 3)], regras(**kw), AGORA)
    if campo is None:
        assert ajustes == []
    else:
        assert [(a.campo, a.valor_novo) for a in ajustes] == [(campo, novo)]


def test_aplicar_revalida():
    from agente_trafego.memoria.aprendizado import AjusteProposto

    with pytest.raises(ValidationError):
        aplicar(regras(), AjusteProposto("aumento_max_24h", D("0.2"), D(5), "x", "x"))


# --- contexto ---

ITENS = tuple(
    Item(f"DIAG-0{n}", f"Item {n}", "DIAG", ("diagnostico",), "quando " * 20, "fazer " * 20,
         "porque " * 20, "explicar", aprovado=True)
    for n in range(1, 6)
)  # fmt: skip


def test_contexto_completo_e_ordem_de_prioridade():
    ficha = FichaCliente(nicho="uniformes", ticket_medio=D(80),
                         linha_editorial=LinhaEditorial(tom_de_voz="próximo"))  # fmt: skip
    fatos = [Fato("contexto", "promo", criado_em=AGORA - timedelta(days=1)),
             Fato("preferencia", "corte só acima de 20%"),
             Fato("protecao", "ad novo", "a1", valido_ate=AGORA + timedelta(days=3))]  # fmt: skip
    b = montar_contexto(ficha=ficha, fatos=fatos, opinioes=[discorda("pausar", 1, "a2")],
                        vendas=[Venda(date(2026, 12, 9), 3, D(450), "c1")], itens=ITENS,
                        versao_conhecimento="abc", com_linha_editorial=True)  # fmt: skip
    t = b.texto
    assert t.index("ad novo") < t.index("uniformes") < t.index("preferencia") < t.index("promo")
    assert "tom de voz" in t and "3 venda(s), R$ 450, campanha c1" in t
    assert b.itens_conhecimento == tuple(i.id for i in ITENS) and b.omitidos == 0
    assert "tom de voz" not in montar_contexto(ficha=ficha).texto


def test_contexto_corta_por_item_e_so_cita_o_que_entrou():
    b = montar_contexto(fatos=[Fato("protecao", "x" * 50, "a1")], itens=ITENS, maximo=700)
    assert len(b.texto) <= 700
    assert 0 < len(b.itens_conhecimento) < len(ITENS) and b.omitidos > 0
    for id_ in b.itens_conhecimento:
        assert f"[{id_}]" in b.texto
    vazio = montar_contexto(itens=ITENS, maximo=10)
    assert vazio.texto == "" and vazio.itens_conhecimento == () and vazio.omitidos == len(ITENS)


@settings(max_examples=200, deadline=None)
@given(
    st.lists(st.tuples(st.sampled_from(["contexto", "protecao", "correcao", "preferencia"]),
                       st.text(min_size=1, max_size=400)), max_size=30),
    st.integers(0, 4000),
    st.integers(0, 5),
)  # fmt: skip
def test_contexto_nunca_passa_do_maximo(fatos, maximo, n_itens):
    b = montar_contexto(fatos=[Fato(t, x, "a1") for t, x in fatos], itens=ITENS[:n_itens],
                        maximo=maximo)  # fmt: skip
    assert len(b.texto) <= maximo
