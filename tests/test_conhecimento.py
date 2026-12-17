import shutil
from dataclasses import fields
from pathlib import Path

import pytest

from agente_trafego.conhecimento import ErroBase, carregar_base
from agente_trafego.conhecimento.carregador import PASTA_PADRAO
from agente_trafego.decisao.estrutura import LimitesEstrutura
from agente_trafego.decisao.rastreamento import LimitesRastreamento

ITEM = """## TST-01 Um item
Etiquetas: teste, inicio

### Quando se aplica
Sempre.

### O que fazer
Algo.

### Por quê
Porque sim.

### Como explicar ao gestor
Assim.
"""

CABECALHO = """---
prefixo: TST
titulo: Teste
versao: 1
status: {status}
revisado_por: {revisor}
revisado_em: {data}
---
# Teste

"""


@pytest.fixture
def pasta(tmp_path: Path) -> Path:
    (tmp_path / "playbooks").mkdir()
    shutil.copy(PASTA_PADRAO / "referencias.yaml", tmp_path / "referencias.yaml")
    return tmp_path


def escrever(pasta: Path, corpo: str, status="rascunho", revisor="", data="", nome="teste.md"):
    texto = CABECALHO.format(status=status, revisor=revisor, data=data) + corpo
    (pasta / "playbooks" / nome).write_text(texto, encoding="utf-8")


def test_base_real_carrega_e_bate_com_o_motor():
    base = carregar_base()
    assert {p.cabecalho.prefixo for p in base.playbooks} >= {"DIAG", "CAUSA", "RAST", "ESTR"}
    assert base.referencias.rastreamento == LimitesRastreamento()
    assert base.referencias.estrutura == LimitesEstrutura()
    for item in base.itens(apenas_aprovados=False):
        assert item.etiquetas and item.quando and item.como_explicar
    # Rascunhos não aparecem para os módulos até a revisão.
    assert all(i.aprovado for i in base.itens())


def test_busca_aprovacao_e_versao(pasta):
    escrever(pasta, ITEM + ITEM.replace("TST-01 Um item", "TST-02 Outro").replace(
        "teste, inicio", "outra"))  # fmt: skip
    rascunho = carregar_base(pasta)
    assert rascunho.itens() == [] and len(rascunho.itens(apenas_aprovados=False)) == 2
    escrever(pasta, ITEM + ITEM.replace("TST-01 Um item", "TST-02 Outro").replace(
        "teste, inicio", "outra, teste"), status="aprovado", revisor="Marcelus",
        data="2026-12-10")  # fmt: skip
    base = carregar_base(pasta)
    assert base.versao != rascunho.versao
    assert [i.id for i in base.buscar(etiquetas={"teste", "inicio"})] == ["TST-01", "TST-02"]
    assert [i.id for i in base.buscar(etiquetas={"outra"})] == ["TST-02"]
    assert [i.id for i in base.buscar(playbook="tst")] == ["TST-01", "TST-02"]
    assert base.buscar(playbook="XYZ") == []
    assert base.item("tst-02").titulo == "Outro" and base.item("NADA-01") is None
    assert "[TST-01] Um item" in base.item("TST-01").texto()


@pytest.mark.parametrize(
    ("corpo", "kw", "erro"),
    [
        (ITEM.replace("### Por quê\nPorque sim.\n", ""), {}, "Por quê"),
        (ITEM.replace("### Como explicar ao gestor\nAssim.\n", "### Como explicar ao gestor\n"),
         {}, "vazia"),
        (ITEM + "### Bobagem\nx\n", {}, "desconhecida"),
        (ITEM + "### Fontes\nsem link\n", {}, "nenhuma URL"),
        (ITEM.replace("Etiquetas: teste, inicio\n", ""), {}, "Etiquetas"),
        (ITEM.replace("Etiquetas: teste, inicio", "Etiquetas: ,"), {}, "etiqueta"),
        (ITEM.replace("TST-01", "ABC-01"), {}, "começar com TST-"),
        (ITEM + ITEM, {}, "repetido"),
        (ITEM + "### Por quê\nde novo\n", {}, "repetida"),
        ("sem itens", {}, "nenhum item"),
        (ITEM, {"status": "aprovado"}, "revisado_por"),
        (ITEM, {"status": "talvez"}, "cabeçalho inválido"),
    ],
)  # fmt: skip
def test_playbook_malformado_falha(pasta, corpo, kw, erro):
    escrever(pasta, corpo, **kw)
    with pytest.raises(ErroBase, match=erro):
        carregar_base(pasta)


def test_sem_cabecalho_prefixo_repetido_e_sem_referencias(pasta):
    (pasta / "playbooks" / "x.md").write_text("# sem cabeçalho", encoding="utf-8")
    with pytest.raises(ErroBase, match="cabeçalho"):
        carregar_base(pasta)
    (pasta / "playbooks" / "x.md").unlink()
    escrever(pasta, ITEM, nome="a.md")
    escrever(pasta, ITEM.replace("TST-01", "TST-09"), nome="b.md")
    with pytest.raises(ErroBase, match="prefixo TST repetido"):
        carregar_base(pasta)
    (pasta / "referencias.yaml").unlink()
    with pytest.raises(ErroBase, match="falta"):
        carregar_base(pasta)


@pytest.mark.parametrize(
    ("troca", "erro"),
    [
        (("  alteracoes_repetidas: 2\n", ""), "alteracoes_repetidas"),
        (("  queda_brusca: 0.5\n", "  queda_brusca: 0.5\n  inventado: 1\n"), "inventado"),
        (("  anuncios_min: 2\n", "  anuncios_min: 9\n"), "anuncios_min"),
        (("  queda_brusca: 0.5\n", "  queda_brusca: 2\n"), "queda_brusca"),
        (("    - https://www.facebook.com/business/help/537699989762051\n",
          "    - nao-e-url\n"), "não é URL"),
        (("versao: 1\n", "versao: 1\n: : :\n"), "referencias.yaml"),
    ],
)  # fmt: skip
def test_referencias_malformadas_falham(pasta, troca, erro):
    ref = pasta / "referencias.yaml"
    texto = ref.read_text(encoding="utf-8")
    assert troca[0] in texto
    ref.write_text(texto.replace(troca[0], troca[1], 1), encoding="utf-8")
    with pytest.raises(ErroBase, match=erro):
        carregar_base(pasta)


def test_referencias_cobrem_todos_os_campos_do_motor():
    base = carregar_base()
    for limites in (base.referencias.rastreamento, base.referencias.estrutura):
        assert all(getattr(limites, f.name) is not None for f in fields(limites))
