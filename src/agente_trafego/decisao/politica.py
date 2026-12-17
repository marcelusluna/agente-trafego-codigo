"""Política de segurança numérica (ARQUITETURA.md, seção 8.6).

Função pura usada no planejamento, no `avaliar_autonomia`, no `montar_proposta` e de
novo no `validar_politica` do Grafo de Execução. Devolve a lista de violações: vazia
quer dizer "pode". Nenhuma regra aqui depende de LLM ou de rede.

1. Nenhum orçamento resultante acima do teto diário.
2. Soma dos orçamentos diários ativos x dias restantes + gasto do mês <= teto mensal.
3. Nenhum aumento acima de `aumento_max_24h` nem redução acima de `reducao_max_24h`
   sobre o valor de 24 horas atrás.
4. Nenhum ajuste de orçamento durante a fase de aprendizado (pausa pode).
5. Nenhum ajuste de orçamento no mesmo objeto antes do intervalo mínimo.
6. Nenhuma ação em conta com problema de pagamento ou não ativa.
7. Dinheiro sempre `Decimal`, positivo e em centavos inteiros.
"""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum

from agente_trafego.decisao.regras import RegrasConta
from agente_trafego.decisao.tipos import CENTAVO, DadosConta


class TipoAcao(StrEnum):
    PAUSAR = "pausar"
    AJUSTAR_ORCAMENTO = "ajustar_orcamento"
    PEDIDO_CRIATIVO = "pedido_criativo"  # não mexe na plataforma: vai para o gestor


@dataclass(frozen=True)
class Acao:
    tipo: TipoAcao
    objeto_id: str
    motivo: str
    valor_atual: Decimal | None = None
    valor_novo: Decimal | None = None
    evidencia: dict = field(default_factory=dict)

    @property
    def mexe_na_plataforma(self) -> bool:
        return self.tipo != TipoAcao.PEDIDO_CRIATIVO


def orcamentos_ativos(dados: DadosConta) -> dict[str, Decimal]:
    """Orçamento diário de cada objeto ativo que carrega verba."""
    return {o.id: o.orcamento for o in dados.objetos if o.ativo and o.orcamento is not None}


def violacoes(
    acao: Acao,
    dados: DadosConta,
    regras: RegrasConta,
    orcamentos: dict[str, Decimal] | None = None,
) -> list[str]:
    """Regras da seção 8.6 que a ação quebra. `orcamentos` permite validar uma ação
    depois de outras do mesmo plano (o teto mensal olha o conjunto)."""
    if not acao.mexe_na_plataforma:
        return []
    erros: list[str] = []
    estado = dados.estado
    if not estado.ativa or estado.problema_pagamento:
        erros.append("6: conta não ativa ou com problema de pagamento")

    obj = dados.objeto(acao.objeto_id)
    if obj is None:
        return [*erros, "objeto desconhecido"]

    if acao.tipo == TipoAcao.PAUSAR:
        if not obj.ativo:
            erros.append("objeto já não está ativo")
        return erros

    # A partir daqui: ajuste de orçamento.
    novo, atual = acao.valor_novo, obj.orcamento
    if not isinstance(novo, Decimal) or novo <= 0 or novo != novo.quantize(CENTAVO):
        return [*erros, "7: valor novo precisa ser Decimal positivo em centavos"]
    if atual is None:
        return [*erros, "objeto não tem orçamento próprio (a verba está no pai)"]
    if acao.valor_atual is not None and acao.valor_atual != atual:
        erros.append("valor atual da ação não confere com o orçamento atual")
    if novo > regras.teto_orcamento_diario:
        erros.append("1: acima do teto de orçamento diário")

    base = obj.orcamento_24h_atras if obj.orcamento_24h_atras is not None else atual
    if novo > base * (1 + regras.aumento_max_24h):
        erros.append("3: aumento acima do máximo em 24 horas")
    if novo < base * (1 - regras.reducao_max_24h):
        erros.append("3: redução acima do máximo em 24 horas")

    if obj.em_aprendizado:
        erros.append("4: objeto em fase de aprendizado")
    if obj.ultimo_ajuste is not None:
        intervalo = timedelta(hours=regras.intervalo_min_entre_ajustes_h)
        if dados.agora - obj.ultimo_ajuste < intervalo:
            erros.append("5: ajuste anterior há menos que o intervalo mínimo")

    if novo > atual:
        soma = dict(orcamentos if orcamentos is not None else orcamentos_ativos(dados))
        soma[obj.id] = novo
        projecao = estado.gasto_mes + sum(soma.values()) * estado.dias_restantes_mes
        if projecao > regras.teto_orcamento_mensal:
            erros.append("2: projeção do mês passa do teto mensal")
    return erros
