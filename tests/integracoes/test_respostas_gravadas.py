"""Coleta completa sobre respostas reais da Meta, gravadas e anonimizadas.

Os arquivos em `respostas/` vêm de `scripts/gravar_respostas_meta.py` (contas reais,
3 dias, até 10 itens por resposta, nomes/textos/ids/endereços trocados). Eles provam
que os conversores entendem o formato que a Meta devolve de verdade, que muda mais do
que a documentação diz.
"""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from grafo_falso import api_falsa
from sqlalchemy import func, select
from test_coleta import criar_conta

from agente_trafego.db.models import AlteracaoConta, MetricaDiaria, ObjetoAnuncio, SinalRastreamento
from agente_trafego.integracoes.coleta import coletar_conta

PASTA = Path(__file__).parent / "respostas"


def carregar(nome):
    return json.loads((PASTA / f"meta_conta_{nome}.json").read_text())


def reproduzir(gravado):
    """Responde cada chamada com a resposta gravada do mesmo método, caminho e agregação."""
    respostas = {}
    for r in gravado["respostas"]:
        chave = (r["metodo"], r["caminho"], r["params"].get("aggregation"))
        respostas.setdefault(chave, (r["status"], r["corpo"]))

    def rotas(metodo, caminho, params):
        return respostas.get((metodo, caminho, params.get("aggregation")), (200, {"data": []}))

    return rotas


@pytest.mark.parametrize("nome", ["pixel", "mensagens"])
async def test_converte_respostas_reais(nome):
    gravado = carregar(nome)
    api, _, _ = api_falsa(reproduzir(gravado))
    conta = gravado["conta"]
    inicio, fim = date.fromisoformat(gravado["inicio"]), date.fromisoformat(gravado["fim"])

    estrutura = await api.estrutura(conta)
    tipos = {o.tipo.value for o in estrutura.objetos}
    assert tipos == {"campanha", "conjunto", "anuncio"}
    assert all(o.nome and o.status for o in estrutura.objetos)
    conjuntos = [o for o in estrutura.objetos if o.tipo.value == "conjunto"]
    assert any("evento_otimizacao" in c.detalhes for c in conjuntos)
    assert estrutura.criativos and all(c.tipo_midia for c in estrutura.criativos)

    metricas = await api.metricas_diarias(conta, inicio, fim)
    assert metricas and all(inicio <= m.data <= fim and m.gasto >= 0 for m in metricas)

    sinais = await api.sinais_rastreamento(conta, inicio, fim)
    agora = datetime.now(UTC)
    alteracoes = await api.historico_alteracoes(conta, agora - timedelta(days=3), agora)
    if nome == "pixel":
        assert sinais and {s.origem for s in sinais} >= {"todas"}
    else:
        assert alteracoes and len({a.externo_id for a in alteracoes}) == len(alteracoes)
        assert any(a.detalhe.get("app_nome") == "Power Editor" for a in alteracoes)


@pytest.mark.parametrize("nome", ["pixel", "mensagens"])
async def test_coleta_de_respostas_reais_duas_vezes_nao_duplica(session, nome):
    gravado = carregar(nome)
    conta = await criar_conta(session, externo=gravado["conta"])
    hoje = date.fromisoformat(gravado["fim"]) + timedelta(days=1)

    async def contagens():
        return [
            await session.scalar(select(func.count()).select_from(m))
            for m in (ObjetoAnuncio, MetricaDiaria, SinalRastreamento, AlteracaoConta)
        ]

    api, _, _ = api_falsa(reproduzir(gravado))
    primeira = await coletar_conta(session, conta, api, dias=3, hoje=hoje)
    antes = await contagens()
    segunda = await coletar_conta(session, conta, api, dias=3, hoje=hoje)

    assert await contagens() == antes
    assert antes[1] == primeira.metricas > 0
    assert segunda.alteracoes_novas == 0
