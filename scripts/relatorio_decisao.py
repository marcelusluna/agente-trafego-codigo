"""Relatório de uma conta: o espelho da BM e, se o gestor definiu metas, a análise.

Uso: uv run python scripts/relatorio_decisao.py --telefone 55... --conta act_123 [--dias 7]

A primeira parte mostra os números como o Gerenciador de Anúncios: campanhas, conjuntos e
anúncios com status, orçamento, gasto, resultados e custo por resultado. Não há meta,
julgamento nem estimativa nela.

A análise (classificação, ações que o motor tomaria, causa da variação e checagens) só
aparece quando a conta tem metas definidas pelo gestor (definir_regras.py). Sem metas, o
relatório diz isso em vez de inventar um alvo. Não altera nada na conta nem no banco.
"""

import argparse
import asyncio
import sys
from collections import Counter
from datetime import timedelta
from decimal import Decimal

from agente_trafego.conhecimento import carregar_base
from agente_trafego.db.contas import contas_visiveis, regras_vigentes, versao_vigente
from agente_trafego.db.leitura_decisao import montar_dados
from agente_trafego.db.memoria import fatos_vigentes, opinioes_desde, vendas_no_periodo
from agente_trafego.db.repositorios import usuario_por_telefone
from agente_trafego.db.session import get_sessionmaker
from agente_trafego.decisao import causa, estrutura, rastreamento
from agente_trafego.decisao.acoes import planejar_acoes
from agente_trafego.decisao.classificacao import Estado, classificar_conta
from agente_trafego.decisao.espelho import espelho, totais_por_resultado
from agente_trafego.decisao.metricas import Totais, agregar, janela
from agente_trafego.decisao.tipos import DadosConta, Tipo
from agente_trafego.memoria.aprendizado import DIAS_PADRAO, propor_ajustes


def reais(v) -> str:
    if v is None:
        return "-"
    return f"R$ {float(v):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def milhar(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def pct(v) -> str:
    return "-" if v is None else f"{v * 100:+.0f}%"


def imprimir_espelho(dados: DadosConta, inicio, fim) -> list:
    linhas = espelho(dados, inicio, fim)
    conta = [x for x in linhas if x.nivel == 0]
    gasto = sum((x.gasto for x in conta), start=Totais().gasto)
    impressoes = sum(x.impressoes for x in conta)
    cliques_link = sum(x.cliques_link for x in conta)
    print("## Conta")
    print(f"- valor usado {reais(gasto)}; impressões {milhar(impressoes)}; "
          f"cliques no link {milhar(cliques_link)}")  # fmt: skip
    for nome_res, (qtd, gasto_res) in totais_por_resultado(linhas).items():
        custo = gasto_res / qtd if qtd else None
        print(f"- {qtd:.0f} {nome_res} (custo por resultado {reais(custo)})")
    print()
    print("## Campanhas, conjuntos e anúncios (ativos ou com gasto no período)")
    print(f"{'':54} {'status':8} {'orçamento':>11} {'valor usado':>12} {'resultados':>10} "
          f"{'custo/res.':>10} {'CTR':>6} {'CPM':>9}")  # fmt: skip
    for x in linhas:
        o = x.objeto
        status = "arquivado" if o.arquivado else ("ativo" if o.ativo else "pausado")
        rotulo = ("  " * x.nivel + o.nome)[:54]
        res = "-" if x.resultados is None else f"{x.resultados:.0f}"
        ctr = "-" if x.ctr is None else f"{x.ctr * 100:.2f}%".replace(".", ",")
        print(f"{rotulo:54} {status:8} {reais(o.orcamento) if o.orcamento else '':>11} "
              f"{reais(x.gasto):>12} {res:>10} {reais(x.custo_por_resultado):>10} {ctr:>6} "
              f"{reais(x.cpm):>9}")  # fmt: skip
        if x.nivel == 1 and x.resultado:
            print(f"{'':4}{'resultado: ' + x.resultado}")
    print("\nAlcance e frequência não aparecem: a coleta guarda o alcance por dia, e a soma")
    print("dos dias não é o alcance do período (confira no Gerenciador).\n")
    return linhas


def nome(dados: DadosConta, oid: str, n: int = 60) -> str:
    o = dados.objeto(oid)
    return (o.nome if o else oid)[:n]


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--telefone", required=True)
    p.add_argument("--conta", required=True)
    p.add_argument("--dias", type=int, default=7, help="período do espelho (padrão 7 dias)")
    a = p.parse_args()
    ref = a.conta.removeprefix("act_")

    async with get_sessionmaker()() as s:
        encontrado = await usuario_por_telefone(s, a.telefone)
        if encontrado is None:
            print("Usuário não encontrado.")
            return 1
        usuario, org = encontrado
        contas = [c for c in await contas_visiveis(s, usuario) if c.conta_externa_id == ref]
        if not contas:
            print("Conta não encontrada.")
            return 1
        conta = contas[0]
        regras = await regras_vigentes(s, organizacao_id=org.id, conta_id=conta.id)
        dados, inferido = await montar_dados(
            s, conta, evento_conversao=regras.evento_conversao if regras else None
        )
        inicio, fim = janela(dados.hoje, a.dias)
        fatos = await fatos_vigentes(s, conta, dados.agora)
        vendas = await vendas_no_periodo(s, conta, inicio, fim)
        ajustes = []
        if regras is not None:
            vigente = await versao_vigente(s, organizacao_id=org.id, conta_id=conta.id)
            opinioes = await opinioes_desde(s, conta, dados.agora - timedelta(days=DIAS_PADRAO))
            ajustes = propor_ajustes(opinioes, regras, dados.agora, desde=vigente.criado_em)
    base = carregar_base()

    print(f"# {conta.nome} (act_{conta.conta_externa_id})")
    print(f"Período: {inicio:%d/%m/%Y} a {fim:%d/%m/%Y} ({a.dias} dias, até ontem)\n")
    linhas = imprimir_espelho(dados, inicio, fim)
    if vendas:
        qtd = sum(v.quantidade for v in vendas)
        gasto = sum((x.gasto for x in linhas if x.nivel == 0), start=Decimal(0))
        receita = [v.valor for v in vendas if v.valor is not None]
        print("## Vendas que você informou no período")
        print(f"- {qtd} venda(s); custo por venda {reais(gasto / qtd)}"
              + (f"; receita informada {reais(sum(receita))}" if receita else ""))  # fmt: skip
        print()
    if fatos:
        print("## O que você me ensinou sobre esta conta")
        for f in fatos:
            alvo = f" [{nome(dados, f.objeto_externo_id, 40)}]" if f.objeto_externo_id else ""
            ate = f" (até {f.valido_ate:%d/%m})" if f.valido_ate else ""
            print(f"- {f.tipo.value}{alvo}: {f.texto}{ate}")
        print()

    if regras is None:
        print("## Análise")
        print("- Esta conta ainda não tem metas definidas. A análise (o que está bom, o que")
        print("  pausar, onde pôr verba) só usa as metas que você passar; nada é inventado.")
        print("- Defina com: definir_regras.py --conta act_... --metrica cpa --alvo-cpa ...")
        return 0

    print("## Análise com base nas metas que você definiu")
    print(f"- alvo de custo por resultado {reais(regras.alvo_cpa)}; teto diário "
          f"{reais(regras.teto_orcamento_diario)}; teto mensal {reais(regras.teto_orcamento_mensal)}")  # fmt: skip
    print(f"- conversão considerada: {dados.evento_conversao}"
          + (" (você não definiu; usei a mais frequente em 30 dias)" if inferido else ""))  # fmt: skip
    print()

    classes = classificar_conta(dados, regras)
    print("## Classificação dos anúncios (gastaram nos últimos 14 dias)")
    print(
        "- "
        + ", ".join(
            f"{e.value}: {n}" for e, n in Counter(c.estado for c in classes.values()).most_common()
        )
    )
    ordem = [Estado.VENCEDOR, Estado.CANSANDO, Estado.PERDEDOR, Estado.PROMISSOR, Estado.SEM_DADOS]
    por_anuncio = agregar(dados.dias, *janela(dados.hoje, 7), Tipo.ANUNCIO)
    for estado in ordem:
        itens = sorted((c for c in classes.values() if c.estado == estado),
                       key=lambda c: -por_anuncio.get(c.anuncio_id, Totais()).gasto)  # fmt: skip
        for c in itens[:8]:
            o = dados.objeto(c.anuncio_id)
            t = por_anuncio.get(c.anuncio_id, Totais())
            j = c.justificativa
            extra = ""
            if "p_bate_alvo" in j:
                extra = f" | chance de bater o alvo {j['p_bate_alvo']:.0%}"
            if j.get("cpa_3d_sobre_historico"):
                extra += f" | custo 3d = {j['cpa_3d_sobre_historico']:.1f}x o histórico"
            print(f"  [{estado.value:9}] {'ATIVO ' if o and o.ativo else 'pausado'} "
                  f"{nome(dados, c.anuncio_id, 45):45} gasto {reais(t.gasto):>12} "
                  f"conv {t.conversoes:>4.0f} CPA {reais(t.cpa):>10}{extra}")  # fmt: skip
        if len(itens) > 8:
            print(f"  ... e mais {len(itens) - 8} {estado.value}")
    print()

    plano = planejar_acoes(dados, classes, regras)
    print("## Ações que o motor tomaria (nada foi executado)")
    for ac in plano.acoes or []:
        valor = f" {reais(ac.valor_atual)} -> {reais(ac.valor_novo)}" if ac.valor_novo else ""
        print(f"- {ac.tipo.value}: {nome(dados, ac.objeto_id)}{valor} ({ac.motivo})")
    if not plano.acoes:
        print("- nenhuma")
    if plano.bloqueadas:
        print("\nBarradas pela política de segurança:")
        for ac, erros in plano.bloqueadas:
            print(f"- {ac.tipo.value} {nome(dados, ac.objeto_id)}: {'; '.join(erros)}")
    for obs in plano.observacoes:
        print(f"- obs: {obs}")
    print()

    d = causa.decompor(dados)
    print(f"## Por que o CPA mudou? ({d.periodo_atual[0]:%d/%m}-{d.periodo_atual[1]:%d/%m} "
          f"contra {d.periodo_anterior[0]:%d/%m}-{d.periodo_anterior[1]:%d/%m})")  # fmt: skip
    print(f"- CPA {reais(d.cpa_antes)} -> {reais(d.cpa_depois)} ({pct(d.variacao_cpa)})")
    for f in d.fatores:
        efeito = "piorou" if f.contribuicao > 0 else "melhorou"
        print(f"  - {f.rotulo}: {f.antes:.4g} -> {f.depois:.4g}, {efeito} o CPA "
              f"({f.peso:.0%} da variação)")  # fmt: skip
    if d.mix:
        print(f"- mix de verba entre campanhas: {d.mix['efeito_mix'] * 1000:+.2f} conversões "
              f"por R$ 1.000; desempenho das campanhas: {d.mix['efeito_desempenho'] * 1000:+.2f}")  # fmt: skip
        for e in d.mix["principais"][:3]:
            print(f"  - {e['nome'][:50]}: fatia {e['fatia_antes']:.0%} -> {e['fatia_depois']:.0%}")
    ev = d.eventos
    print(f"- no período: {ev['alteracoes']} alterações, {ev['anuncios_novos']} anúncios novos, "
          f"eventos do pixel {ev['eventos_pixel_antes']} -> {ev['eventos_pixel_depois']}")  # fmt: skip
    if ev["alteracoes_por_app"]:
        print(f"  - por app: {ev['alteracoes_por_app']}")
    for obs in d.observacoes:
        print(f"- obs: {obs}")
    print()

    print("## Checagens de rastreamento")
    for ach in rastreamento.checar(dados, base.referencias.rastreamento) or []:
        print(
            f"- [{ach.gravidade.value}] {ach.titulo}"
            + (f" ({len(ach.objetos)} objeto(s))" if ach.objetos else "")
        )
    print("\n## Checagens de estrutura")
    achados = estrutura.checar(dados, regras.alvo_cpa, base.referencias.estrutura)
    for codigo, n in Counter(x.codigo for x in achados).most_common():
        exemplo = next(x for x in achados if x.codigo == codigo)
        alvo = nome(dados, exemplo.objetos[0], 40) if exemplo.objetos else ""
        print(f"- {codigo} ({n}x). Ex.: {exemplo.titulo}" + (f" [{alvo}]" if alvo else ""))
    if not achados:
        print("- nada encontrado")
    if ajustes:
        print("\n## Ajustes de regra que proponho (só mudam se você aceitar)")
        for aj in ajustes:
            print(f"- {aj.campo}: {aj.valor_atual} -> {aj.valor_novo}. {aj.explicacao}")
            print(f"  aceitar: ensinar.py aceitar-ajuste --conta act_{conta.conta_externa_id} "
                  f"--campo {aj.campo}")  # fmt: skip
    itens = base.buscar(etiquetas={"diagnostico"})
    print(f"\nBase de conhecimento {base.versao}: {len(itens)} item(ns) aprovado(s) de "
          f"diagnóstico; {len(base.itens(apenas_aprovados=False))} no total aguardando ou "
          "já com revisão.")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
