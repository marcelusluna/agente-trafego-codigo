"""O que pede ação hoje numa conta (resumo da manhã).

Funções puras sobre os dados da conta. Cada item traz o fato com números, o que fazer e
quanto dinheiro está em jogo (para ordenar entre todas as contas do gestor). Sem meta
definida, a régua é a própria conta: os últimos 3 dias contra as 4 semanas anteriores.
Com meta de custo por resultado, ela também entra.

Só entra o que um sênior apontaria logo cedo:
0. saúde da conta (saude.py): conta desativada que vinha gastando, saldo pré-pago para 3
   dias ou menos e limite de gasto da conta em 90% ou mais. Conta parada pesa mais que
   qualquer anúncio: o peso multiplica o gasto do dia.
1. pagamento: a Meta acusa problema de pagamento (tudo para).
2. custo_alto: custo por resultado da conta bem acima do normal, com o anúncio que puxa.
3. parou: conjunto ou campanha ativo que vinha gastando e ontem não gastou nada.
4. reprovado: anúncio reprovado num conjunto ativo que vinha entregando.
5. pixel: eventos do pixel despencaram sem queda de cliques.
6. cansando: anúncio com custo dobrado nos últimos 3 dias contra o próprio histórico.
Anúncio, conjunto ou campanha que o gestor protegeu ("não mexe nisso") não aparece em
nenhum ponto, nem o que está dentro dele.
7. ritmo do mês (ritmo.py), quando o gestor cadastrou verba ou meta: verba que vai estourar,
   verba que vai sobrar (da metade do mês em diante) e meta de resultados atrasada. A chave
   leva o mês; o envio não repete o mesmo aviso por 7 dias.
"""

from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any

from agente_trafego.decisao.metricas import Totais, agregar, janela
from agente_trafego.decisao.rastreamento import LimitesRastreamento, _queda_brusca
from agente_trafego.decisao.tipos import DadosConta, Objeto, Tipo
from agente_trafego.escrita.analise import rotulo
from agente_trafego.grafos.comando.numeros import inteiro, reais
from agente_trafego.ritmo import calcular, conjuntos_por_custo
from agente_trafego.saude import decimal, dica_reprovacao, texto_motivo_desativacao

ZERO = Decimal(0)
SUBIDA_CUSTO = Decimal("1.5")  # custo 50% acima do normal
FADIGA = Decimal(2)  # custo do anúncio dobrado contra o próprio histórico
RESULTADOS_BASE = 10  # resultados mínimos nas 4 semanas para haver régua
FATIA_RELEVANTE = Decimal("0.30")  # anúncio que puxa: 30% ou mais do gasto
GASTO_MINIMO_PAROU = Decimal(10)  # R$ por dia para valer apontar que parou
PESO_PAGAMENTO = Decimal(5)  # pagamento para tudo: sobe na fila
DIAS_SALDO = Decimal(3)  # saldo pré-pago para 3 dias ou menos
USO_LIMITE = Decimal("0.9")  # 90% do limite de gasto da conta
GASTO_MINIMO_SAUDE = Decimal(1)  # R$ por dia: conta parada há tempo não é novidade
ESTOURO = Decimal("1.10")  # projeção 10% acima da verba
SOBRA = Decimal("0.85")  # projeção 15% abaixo da verba (ou da meta de resultados)
DIA_SOBRA = 15  # sobra só é aviso da metade do mês em diante
DIA_META = 10  # antes disso, poucos dias para projetar resultados
TIPOS_RITMO = {"verba_estoura", "verba_sobra", "meta_atrasada"}

NOME_TIPO = {"anuncio": "anúncio", "conjunto": "conjunto", "campanha": "campanha"}


@dataclass
class Item:
    chave: str  # tipo:objeto, para não repetir o que o gestor já viu
    tipo: str
    conta_id: str
    conta_nome: str
    texto: str
    em_jogo: Decimal  # reais por dia em risco, para ordenar
    acao: dict[str, Any] | None = None  # {"acao": "pausar", "objeto": {...}}
    objetos: list[str] = field(default_factory=list)
    base: dict[str, Any] | None = None  # número de antes, para o retorno do acompanhamento
    botoes: list[list[str]] | None = None  # [id, título] quando não são os padrão
    acomp: dict[str, Any] | None = None  # o que muda no acompanhamento se o item for enviado

    def para_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["em_jogo"] = str(self.em_jogo)
        return d


def _cpa(t: Totais | None) -> Decimal | None:
    return t.gasto / t.conversoes if t and t.conversoes else None


def protegidos(dados: DadosConta) -> set[str]:
    """Objetos que o gestor mandou não mexer, com tudo que está dentro deles."""
    ids = {r.objeto_id for r in dados.restricoes if not r.tipo_acao}
    while True:
        novos = {o.id for o in dados.objetos if o.pai_id in ids and o.id not in ids}
        if not novos:
            return ids
        ids |= novos


def _ativos(dados: DadosConta, tipo: Tipo) -> list[Objeto]:
    fora = protegidos(dados)
    return [o for o in dados.objetos if o.tipo == tipo and o.ativo and o.id not in fora]


def _ref(o: Objeto) -> dict[str, str]:
    return {"id": o.id, "nome": o.nome, "tipo": o.tipo.value}


def detectar(
    dados: DadosConta,
    *,
    conta_id: str,
    conta_nome: str,
    alvo_cpa: Decimal | None = None,
    reprovados: list[tuple[str, str, list[dict]]] = (),
    saude: dict | None = None,
    verba: Decimal | None = None,
    meta: int | None = None,
) -> list[Item]:
    itens: list[Item] = []
    evento = dados.evento_conversao
    i3, f3 = janela(dados.hoje, 3)
    i28, f28 = janela(dados.hoje, 28, deslocamento=3)
    conta3 = agregar(dados.dias, i3, f3).get("conta", Totais())
    conta28 = agregar(dados.dias, i28, f28).get("conta", Totais())
    gasto_dia = conta3.gasto / 3

    def novo(tipo, texto, em_jogo, objeto=None, acao=None, base=None):
        chave = f"{tipo}:{objeto.id if objeto else conta_id}"
        itens.append(Item(chave, tipo, conta_id, conta_nome, texto, em_jogo, acao,
                          [objeto.id] if objeto else [], base))  # fmt: skip

    media7 = agregar(dados.dias, *janela(dados.hoje, 7)).get("conta", Totais()).gasto / 7
    if not dados.estado.ativa:
        if media7 < GASTO_MINIMO_SAUDE:
            return itens  # parada há mais de uma semana: não é novidade
        if not dados.estado.problema_pagamento:
            motivo = texto_motivo_desativacao(saude)
            novo("conta_parada", f"*{conta_nome}*: a Meta bloqueou a conta"
                 + (f" (motivo: {motivo})" if motivo else "")
                 + f" e as campanhas pararam. Ela vinha gastando {reais(media7)} por dia. O "
                 "caminho é pedir revisão em Qualidade da Conta, no Gerenciador de Negócios.",
                 media7 * PESO_PAGAMENTO)  # fmt: skip
            return itens
    itens += _saude(saude, media7, conta_id, conta_nome)

    if dados.estado.problema_pagamento:
        novo("pagamento", f"*{conta_nome}*: a Meta acusa problema de pagamento. Enquanto não "
             "resolver, os anúncios não entregam. Vale avisar o cliente hoje cedo.",
             max(gasto_dia, media7, Decimal(1)) * PESO_PAGAMENTO)  # fmt: skip
        if not dados.estado.ativa:
            return itens  # conta parada: o resto da análise usaria dados velhos

    # --- custo da conta fora do normal ---
    base = _cpa(conta28) if conta28.conversoes >= RESULTADOS_BASE else None
    regua = alvo_cpa or base
    culpado: Objeto | None = None
    if regua and conta3.gasto >= regua * 3:
        cpa3 = _cpa(conta3)
        if cpa3 is None or cpa3 >= regua * SUBIDA_CUSTO:
            nome_r = rotulo(evento)
            contra = (f"contra a meta de {reais(alvo_cpa)}" if alvo_cpa
                      else f"contra {reais(base)} nas 4 semanas antes")  # fmt: skip
            fato = (f"custo por {nome_r} (custo por resultado) em {reais(cpa3)} nos últimos 3 "
                    f"dias, {contra}" if cpa3 else
                    f"{reais(conta3.gasto)} gastos nos últimos 3 dias com zero {rotulo(evento, plural=True)}")  # fmt: skip
            em_jogo = (conta3.gasto - conta3.conversoes * regua) / 3
            anuncios3 = agregar(dados.dias, i3, f3, Tipo.ANUNCIO)
            ruins = []
            for a in _ativos(dados, Tipo.ANUNCIO):
                t = anuncios3.get(a.id)
                if not t or t.gasto < conta3.gasto * FATIA_RELEVANTE:
                    continue
                c = _cpa(t)
                if c is None or c >= regua * SUBIDA_CUSTO:
                    ruins.append((t.gasto, a, t))
            texto = f"*{conta_nome}*: {fato}."
            acao = None
            if ruins:
                _, culpado, t = max(ruins, key=lambda r: r[0])
                fatia = t.gasto / conta3.gasto
                c = _cpa(t)
                custo_ad = f"custo de {reais(c)}" if c else f"zero {rotulo(evento, plural=True)}"
                texto += (f' O anúncio "{culpado.nome}" levou {fatia:.0%} do gasto com '
                          f"{custo_ad}.")  # fmt: skip
                irmaos = [x for x in _ativos(dados, Tipo.ANUNCIO) if x.pai_id == culpado.pai_id]
                if len(irmaos) > 1:
                    texto += " Pausar ele?"
                    acao = {"acao": "pausar", "objeto": _ref(culpado)}
                else:
                    texto += (" É o único ativo do conjunto: o caminho é subir um criativo "
                              "novo antes de pausar. Me manda a peça que eu subo pausada.")  # fmt: skip
            novo("custo_alto", texto, max(em_jogo, ZERO), culpado, acao,
                 {"cpa": str(cpa3) if cpa3 else None, "gasto3": str(conta3.gasto)})  # fmt: skip

    # --- conjunto ou campanha que parou de entregar ---
    ontem = janela(dados.hoje, 1)
    i7, f7 = janela(dados.hoje, 7, deslocamento=1)
    for nivel in (Tipo.CAMPANHA, Tipo.CONJUNTO):
        ontem_t = agregar(dados.dias, *ontem, nivel)
        semana = agregar(dados.dias, i7, f7, nivel)
        for o in _ativos(dados, nivel):
            if o.orcamento is None:
                continue
            media = (semana.get(o.id) or Totais()).gasto / 7
            if media < GASTO_MINIMO_PAROU or (ontem_t.get(o.id) or Totais()).gasto > 0:
                continue
            novo("parou", f'*{conta_nome}*: o {NOME_TIPO[o.tipo.value]} "{o.nome}" não gastou '
                 f"nada ontem e vinha gastando {reais(media)} por dia. Vale olhar se tem "
                 "anúncio reprovado, limite de gasto da conta ou cartão recusado.", media, o)  # fmt: skip

    # --- anúncio reprovado que vinha entregando ---
    anuncios7 = agregar(dados.dias, i7, f7, Tipo.ANUNCIO)
    fora = protegidos(dados)
    for ad_id, nome, motivos in reprovados:
        media = (anuncios7.get(ad_id) or Totais()).gasto / 7
        if media <= 0 or ad_id in fora:
            continue
        o = dados.objeto(ad_id) or Objeto(ad_id, Tipo.ANUNCIO, nome)
        novo("reprovado", texto_reprovado(conta_nome, nome, media, motivos), media, o)

    # --- pixel ---
    if _queda_brusca(dados, LimitesRastreamento()):
        novo("pixel", f"*{conta_nome}*: os eventos do pixel despencaram nos últimos 3 dias "
             "sem queda nos cliques. Cheira a problema de rastreamento no site: vale testar "
             "o pixel antes de mexer em campanha.", gasto_dia)  # fmt: skip

    # --- criativos cansando (um ponto por conta, com todos os anúncios) ---
    i14, f14 = janela(dados.hoje, 14, deslocamento=3)
    anuncios3 = agregar(dados.dias, i3, f3, Tipo.ANUNCIO)
    anuncios14 = agregar(dados.dias, i14, f14, Tipo.ANUNCIO)
    cansados = []
    for a in _ativos(dados, Tipo.ANUNCIO):
        if culpado is not None and a.id == culpado.id:
            continue
        t3, t14 = anuncios3.get(a.id), anuncios14.get(a.id)
        if not t14 or t14.conversoes < 5 or not t3:
            continue
        historico = _cpa(t14)
        if t3.gasto < historico * FADIGA:
            continue
        atual = _cpa(t3)
        if atual is not None and atual < historico * FADIGA:
            continue
        if base and atual is not None and atual <= base:
            continue  # piorou, mas ainda custa menos que a média da conta
        cansados.append((a, historico, atual, (t3.gasto - t3.conversoes * historico) / 3))
    if cansados:
        cansados.sort(key=lambda c: c[3], reverse=True)

        def trecho(c):
            a, historico, atual, _ = c
            agora_ = reais(atual) if atual else f"zero {rotulo(evento, plural=True)}"
            return f'"{a.nome}" ({reais(historico)} para {agora_})'

        if len(cansados) == 1:
            texto = (f"*{conta_nome}*: o anúncio {trecho(cansados[0])} está cansando: custo por "
                     f"{rotulo(evento)} nos últimos 3 dias contra as 2 semanas antes. Me manda um "
                     "criativo novo no mesmo ângulo que eu subo pausado no conjunto.")  # fmt: skip
        else:
            lista = ", ".join(trecho(c) for c in cansados[:3])
            resto = f" e mais {len(cansados) - 3}" if len(cansados) > 3 else ""
            texto = (f"*{conta_nome}*: {len(cansados)} anúncios estão cansando (custo por "
                     f"{rotulo(evento)} dos últimos 3 dias contra as 2 semanas antes): {lista}"
                     f"{resto}. Me manda criativos novos nesses ângulos que eu subo pausados.")  # fmt: skip
        ids = sorted(c[0].id for c in cansados)
        itens.append(Item("cansando:" + "+".join(ids), "cansando", conta_id, conta_nome, texto,
                          sum((c[3] for c in cansados), ZERO), None, ids))  # fmt: skip
    if verba or meta:
        itens += ritmo_do_mes(dados, conta_id=conta_id, conta_nome=conta_nome, verba=verba,
                              meta=meta)  # fmt: skip
    return itens


def custo_recente(dados: DadosConta) -> tuple[Decimal | None, Decimal]:
    """Custo por resultado e gasto da conta nos últimos 3 dias completos."""
    t = agregar(dados.dias, *janela(dados.hoje, 3)).get("conta", Totais())
    return _cpa(t), t.gasto


def ritmo_do_mes(
    dados: DadosConta, *, conta_id: str, conta_nome: str, verba: Decimal | None, meta: int | None
) -> list[Item]:
    r = calcular(dados, verba, meta)
    mes = f"{r.hoje:%Y-%m}"
    evento = dados.evento_conversao
    itens: list[Item] = []
    conjuntos = conjuntos_por_custo(dados)

    def custo(c) -> str:
        return f"{reais(c[2])} por {rotulo(evento)}" if c[2] is not None else "sem resultado"

    if verba and r.dias_passados >= 3 and r.restantes >= 2 and r.projecao > verba * ESTOURO:
        dia = r.dia_estouro()
        caros = [c for c in reversed(conjuntos)][:2]
        dica = ""
        if len(conjuntos) >= 2 and caros:
            nomes = " e ".join(f'"{c[0].nome}" ({custo(c)})' for c in caros)
            dica = f" Os conjuntos mais caros agora são {nomes}; dá para reduzir neles primeiro."
        quando = f"acaba no dia {dia:%d/%m}" if dia and dia > r.hoje else "já acabou"
        texto = (f"*{conta_nome}*: nesse ritmo a verba do mês ({reais(verba)}) {quando} e o mês "
                 f"fecha em {reais(r.projecao)}, {reais(r.projecao - verba)} acima. Já foram "
                 f"{reais(r.gasto)} até ontem, com média de {reais(r.media7)} por dia.{dica}")  # fmt: skip
        itens.append(Item(f"verba_estoura:{conta_id}:{mes}", "verba_estoura", conta_id,
                          conta_nome, texto, (r.projecao - verba) / r.restantes))  # fmt: skip
    elif verba and r.hoje.day >= DIA_SOBRA and r.media7 > 0 and r.projecao < verba * SOBRA:
        sobra = verba - r.projecao
        bons = [c for c in conjuntos if c[2] is not None][:1]
        dica = (f' O conjunto "{bons[0][0].nome}" está a {custo(bons[0])}; dá para colocar mais '
                "verba nele.") if bons else ""  # fmt: skip
        texto = (f"*{conta_nome}*: nesse ritmo vão sobrar uns {reais(sobra)} da verba do mês "
                 f"({reais(verba)}). Foram {reais(r.gasto)} até ontem, com média de "
                 f"{reais(r.media7)} por dia.{dica}")  # fmt: skip
        itens.append(Item(f"verba_sobra:{conta_id}:{mes}", "verba_sobra", conta_id, conta_nome,
                          texto, sobra / r.restantes / 2))  # fmt: skip
    if meta and r.hoje.day >= DIA_META and r.projecao_resultados < meta * SOBRA:
        feitos = int(r.resultados)
        previstos = int(r.projecao_resultados)
        texto = (f"*{conta_nome}*: o mês está com {inteiro(feitos)} {rotulo(evento, plural=True)}"
                 f" e o ritmo leva a uns {inteiro(previstos)}, contra a meta de {inteiro(meta)}."
                 " Vale olhar onde dá para ganhar volume ainda neste mês.")  # fmt: skip
        itens.append(Item(f"meta_atrasada:{conta_id}:{mes}", "meta_atrasada", conta_id,
                          conta_nome, texto, r.media7 / 4))  # fmt: skip
    return itens


def _saude(saude: dict | None, media7: Decimal, conta_id: str, conta_nome: str) -> list[Item]:
    """Saldo pré-pago acabando e limite de gasto da conta perto do fim."""
    if not saude or media7 < GASTO_MINIMO_SAUDE:
        return []
    itens = []
    saldo = decimal(saude, "saldo")
    if saude.get("pre_paga") and saldo is not None and saldo / media7 <= DIAS_SALDO:
        dias = saldo / media7
        if saldo <= 0:
            fato = "o saldo pré-pago acabou e os anúncios param assim que a Meta notar"
        elif dias < 1:
            fato = f"o saldo pré-pago está em {reais(saldo)}, não dá nem para hoje"
        else:
            fato = (f"o saldo pré-pago está em {reais(saldo)}, dá para uns {int(dias)} "
                    f"dia{'s' if int(dias) > 1 else ''}")  # fmt: skip
        texto = (f"*{conta_nome}*: {fato} no ritmo atual ({reais(media7)} por dia). Vale "
                 "avisar o cliente para recarregar hoje.")  # fmt: skip
        peso = PESO_PAGAMENTO if dias < 1 else PESO_PAGAMENTO / 2
        itens.append(Item(f"saldo:{conta_id}", "saldo", conta_id, conta_nome, texto,
                          media7 * peso))  # fmt: skip
    limite, gasto = decimal(saude, "limite"), decimal(saude, "gasto_no_limite")
    if limite and gasto is not None and gasto / limite >= USO_LIMITE:
        resta = max(limite - gasto, Decimal(0))
        dias = resta / media7
        quando = ("já bateu, e os anúncios param" if resta <= 0 else
                  "acaba hoje" if dias < 1 else f"acaba em uns {int(dias)} dia"
                  + ("s" if int(dias) > 1 else ""))  # fmt: skip
        texto = (f"*{conta_nome}*: já usou {reais(gasto)} dos {reais(limite)} do limite de "
                 f"gasto da conta. No ritmo atual ({reais(media7)} por dia), {quando}. Para "
                 "não parar, aumente ou zere o limite em Configurações de pagamento.")  # fmt: skip
        peso = PESO_PAGAMENTO if dias < 1 else PESO_PAGAMENTO / 2
        itens.append(Item(f"limite:{conta_id}", "limite", conta_id, conta_nome, texto,
                          media7 * peso))  # fmt: skip
    return itens


def texto_reprovado(conta_nome: str, nome: str, media: Decimal, motivos: list[dict]) -> str:
    texto = f'*{conta_nome}*: o anúncio "{nome}" foi reprovado pela Meta'
    categoria = (motivos[0].get("categoria") if motivos else None) or None
    if categoria:
        texto += f' por "{categoria}"'
    texto += f" e vinha gastando {reais(media)} por dia."
    dica = dica_reprovacao(categoria)
    if dica:
        texto += f" Nessa categoria, o motivo {dica}."
    texto += (" Me manda o criativo ou o texto corrigido que eu subo pausado no mesmo "
              "conjunto. Se achar que a Meta errou, peça revisão em Qualidade da Conta.")  # fmt: skip
    return texto


def ordenar(itens: list[Item], vistos: set[str], limite: int = 3) -> list[Item]:
    """Os que mais pesam no bolso primeiro, sem o que o gestor já marcou como visto."""
    novos = [i for i in itens if i.chave not in vistos]
    return sorted(novos, key=lambda i: i.em_jogo, reverse=True)[:limite]
