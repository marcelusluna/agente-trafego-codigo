"""Regras de ação (ARQUITETURA.md, seção 8.5): o que fazer com cada classificação.

1. perdedor: pausar o anúncio; se todos os anúncios ativos do conjunto forem
   perdedores, pausar o conjunto e pedir criativos novos.
2. cansando: manter ativo e pedir criativo novo com o ângulo do anúncio que cansou
   (a Meta não tem "reduzir participação" de um anúncio: isso fica como observação).
3. vencedor: se a verba de quem o carrega (conjunto ABO ou campanha CBO) está sendo
   gasta acima de 90% e passou o intervalo mínimo, aumentar até `aumento_max_24h`.
   Se o conjunto ainda tem perdedores ativos, pausá-los vem primeiro (sem aumento neste
   ciclo).
4. promissor: nada.
5. conta acima do alvo (além de `tolerancia_acima_alvo`) por 3 dias seguidos: reduzir a verba dos objetos ativos sem
   vencedores na proporção do excesso (12% pior que o alvo corta 12%), até
   `reducao_max_24h`.

Antes da política, o motor respeita o gestor (seção 10.4): nada em objeto protegido
(nem nos filhos, nem pausa nos pais) e nada que ele já recusou naquele objeto. Essas
ações também voltam em `bloqueadas`, com o motivo dado por ele.

Toda ação passa pela política (seção 8.6) antes de sair. O que a política barra volta em
`bloqueadas`, com o motivo, para o gestor ver o que o motor quis e não pôde fazer.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal

from agente_trafego.decisao.classificacao import Classificacao, Estado
from agente_trafego.decisao.metricas import agregar, janela, por_dia
from agente_trafego.decisao.politica import Acao, TipoAcao, orcamentos_ativos, violacoes
from agente_trafego.decisao.regras import RegrasConta
from agente_trafego.decisao.tipos import CENTAVO, DadosConta, Objeto, Tipo

USO_MINIMO_PARA_ESCALAR = Decimal("0.90")
DIAS_ACIMA_DO_ALVO = 3


@dataclass
class Plano:
    acoes: list[Acao] = field(default_factory=list)
    bloqueadas: list[tuple[Acao, list[str]]] = field(default_factory=list)
    observacoes: list[str] = field(default_factory=list)


def tipo_sugestao(acao: Acao) -> str:
    """Nome da sugestão como o gestor a vê: separa aumento de redução de verba."""
    if acao.tipo == TipoAcao.AJUSTAR_ORCAMENTO:
        sobe = (
            acao.valor_novo is not None
            and acao.valor_atual is not None
            and (acao.valor_novo > acao.valor_atual)
        )
        return "aumentar_orcamento" if sobe else "reduzir_orcamento"
    return acao.tipo.value


def _ancestrais(dados: DadosConta, objeto_id: str) -> list[str]:
    out, atual = [], dados.objeto(objeto_id)
    while atual is not None and atual.pai_id:
        out.append(atual.pai_id)
        atual = dados.objeto(atual.pai_id)
    return out


def barrada_pelo_gestor(acao: Acao, dados: DadosConta) -> str | None:
    """Motivo do gestor que impede a ação, ou None."""
    linhagem = {acao.objeto_id, *_ancestrais(dados, acao.objeto_id)}
    tipo = tipo_sugestao(acao)
    for r in dados.restricoes:
        if r.tipo_acao is None:
            if r.objeto_id in linhagem:
                return f"gestor: protegido ({r.motivo})"
            if acao.tipo == TipoAcao.PAUSAR and acao.objeto_id in _ancestrais(dados, r.objeto_id):
                return f"gestor: pausaria um objeto protegido ({r.motivo})"
        elif r.objeto_id == acao.objeto_id and r.tipo_acao == tipo:
            return f"gestor: já recusou esta sugestão ({r.motivo})"
    return None


def _centavos(valor: Decimal) -> Decimal:
    return valor.quantize(CENTAVO, rounding=ROUND_DOWN)


def portador_da_verba(dados: DadosConta, conjunto_id: str) -> Objeto | None:
    """Onde mora o orçamento do conjunto: nele (ABO) ou na campanha (CBO)."""
    conjunto = dados.objeto(conjunto_id)
    if conjunto is None:
        return None
    if conjunto.orcamento is not None:
        return conjunto
    campanha = dados.objeto(conjunto.pai_id) if conjunto.pai_id else None
    return campanha if campanha is not None and campanha.orcamento is not None else None


def _uso_da_verba(dados: DadosConta, portador: Objeto) -> Decimal | None:
    """Gasto médio diário dos últimos 3 dias sobre o orçamento diário."""
    if not portador.orcamento:
        return None
    nivel = Tipo.CONJUNTO if portador.tipo == Tipo.CONJUNTO else Tipo.CAMPANHA
    t = agregar(dados.dias, *janela(dados.hoje, 3), nivel).get(portador.id)
    if t is None:
        return Decimal(0)
    return (t.gasto / 3) / portador.orcamento


def excesso_sobre_o_alvo(dados: DadosConta, regras: RegrasConta) -> Decimal | None:
    """Quanto a conta ficou pior que o alvo nos últimos 3 dias, se ficou pior em cada um
    deles (0,12 = 12% pior). None se algum dia bateu o alvo ou faltam dias."""
    inicio, fim = janela(dados.hoje, DIAS_ACIMA_DO_ALVO)
    dias = por_dia(dados.dias, inicio, fim)
    if len(dias) < DIAS_ACIMA_DO_ALVO:
        return None
    total = sum((t.gasto for t in dias.values()), Decimal(0))
    if total <= 0:
        return None
    if regras.metrica_principal == "cpa":
        if any(
            t.conversoes > 0 and t.gasto / t.conversoes <= regras.alvo_cpa for t in dias.values()
        ):
            return None
        conv = sum((t.conversoes for t in dias.values()), Decimal(0))
        return Decimal(1) if conv == 0 else (total / conv) / regras.alvo_cpa - 1
    if any(t.gasto > 0 and t.receita / t.gasto >= regras.alvo_roas for t in dias.values()):
        return None
    receita = sum((t.receita for t in dias.values()), Decimal(0))
    return Decimal(1) if receita == 0 else regras.alvo_roas / (receita / total) - 1


def planejar_acoes(
    dados: DadosConta, classificacoes: dict[str, Classificacao], regras: RegrasConta
) -> Plano:
    plano = Plano()
    candidatas: list[Acao] = []
    estado = {a: c.estado for a, c in classificacoes.items()}

    # Anúncios ativos por conjunto.
    ativos_por_conjunto: dict[str, list[Objeto]] = defaultdict(list)
    for o in dados.objetos:
        if o.tipo == Tipo.ANUNCIO and o.ativo and o.pai_id:
            ativos_por_conjunto[o.pai_id].append(o)

    conjuntos_pausados: set[str] = set()
    for conjunto_id, anuncios in sorted(ativos_por_conjunto.items()):
        perdedores = [a for a in anuncios if estado.get(a.id) == Estado.PERDEDOR]
        if perdedores and len(perdedores) == len(anuncios):
            conjunto = dados.objeto(conjunto_id)
            if conjunto is not None and conjunto.ativo:
                conjuntos_pausados.add(conjunto_id)
                candidatas.append(Acao(TipoAcao.PAUSAR, conjunto_id,
                                       "todos os anúncios ativos do conjunto são perdedores",
                                       evidencia={"anuncios": [a.id for a in anuncios]}))  # fmt: skip
                candidatas.append(Acao(TipoAcao.PEDIDO_CRIATIVO, conjunto_id,
                                       "conjunto sem anúncio que funcione: criativos novos"))  # fmt: skip
                continue
        for a in perdedores:
            candidatas.append(
                Acao(
                    TipoAcao.PAUSAR, a.id, "perdedor", evidencia=classificacoes[a.id].justificativa
                )
            )

    for anuncio_id, c in sorted(classificacoes.items()):
        if c.estado == Estado.CANSANDO:
            candidatas.append(Acao(TipoAcao.PEDIDO_CRIATIVO, anuncio_id,
                                   "anúncio cansando: criativo novo com o mesmo ângulo",
                                   evidencia=c.justificativa))  # fmt: skip
            obj = dados.objeto(anuncio_id)
            irmaos = ativos_por_conjunto.get(obj.pai_id, []) if obj and obj.pai_id else []
            if any(estado.get(i.id) == Estado.VENCEDOR for i in irmaos):
                plano.observacoes.append(
                    f"{anuncio_id}: cansando num conjunto com vencedor; a Meta tende a mover a "
                    "entrega para o vencedor sozinha, acompanhe a frequência."
                )

    # Vencedores: aumentar a verba de quem os carrega (uma vez por portador).
    escalados: set[str] = set()
    for anuncio_id, c in sorted(classificacoes.items()):
        if c.estado != Estado.VENCEDOR:
            continue
        obj = dados.objeto(anuncio_id)
        if obj is None or not obj.ativo or not obj.pai_id or obj.pai_id in conjuntos_pausados:
            continue
        if any(estado.get(i.id) == Estado.PERDEDOR for i in ativos_por_conjunto[obj.pai_id]):
            continue  # pausar perdedores primeiro
        portador = portador_da_verba(dados, obj.pai_id)
        if portador is None or not portador.ativo or portador.id in escalados:
            continue
        uso = _uso_da_verba(dados, portador)
        if uso is None or uso < USO_MINIMO_PARA_ESCALAR:
            continue
        novo = min(
            _centavos(portador.orcamento * (1 + regras.aumento_max_24h)),
            regras.teto_orcamento_diario,
        )
        if novo <= portador.orcamento:
            continue
        escalados.add(portador.id)
        candidatas.append(Acao(TipoAcao.AJUSTAR_ORCAMENTO, portador.id,
                               "vencedor com verba quase toda gasta",
                               valor_atual=portador.orcamento, valor_novo=novo,
                               evidencia={"anuncio": anuncio_id, "uso_verba": float(uso)}))  # fmt: skip

    # Conta acima do alvo por 3 dias: reduzir quem não tem vencedor.
    excesso = excesso_sobre_o_alvo(dados, regras)
    if excesso is not None and excesso > regras.tolerancia_acima_alvo:
        corte = min(regras.reducao_max_24h, excesso)
        com_vencedor = set()
        for anuncio_id, c in classificacoes.items():
            obj = dados.objeto(anuncio_id)
            if c.estado == Estado.VENCEDOR and obj and obj.pai_id:
                p = portador_da_verba(dados, obj.pai_id)
                if p:
                    com_vencedor.add(p.id)
        for o in sorted(dados.objetos, key=lambda o: o.id):
            if (not o.ativo or o.orcamento is None or o.id in com_vencedor
                    or o.id in escalados or o.id in conjuntos_pausados):  # fmt: skip
                continue
            novo = _centavos(o.orcamento * (1 - corte)).max(CENTAVO)
            if novo < o.orcamento:
                candidatas.append(Acao(TipoAcao.AJUSTAR_ORCAMENTO, o.id,
                                       f"conta {excesso:.0%} acima do alvo há 3 dias e sem "
                                       "vencedor aqui", valor_atual=o.orcamento, valor_novo=novo,
                                       evidencia={"excesso": float(excesso)}))  # fmt: skip

    # Política: valida na ordem, acumulando o efeito das ações aceitas no teto mensal.
    orcamentos = orcamentos_ativos(dados)
    for acao in candidatas:
        motivo_gestor = barrada_pelo_gestor(acao, dados)
        if motivo_gestor:
            plano.bloqueadas.append((acao, [motivo_gestor]))
            continue
        erros = violacoes(acao, dados, regras, orcamentos)
        if erros:
            plano.bloqueadas.append((acao, erros))
            continue
        plano.acoes.append(acao)
        if acao.tipo == TipoAcao.AJUSTAR_ORCAMENTO:
            orcamentos[acao.objeto_id] = acao.valor_novo
        elif acao.tipo == TipoAcao.PAUSAR:
            orcamentos.pop(acao.objeto_id, None)
    return plano
