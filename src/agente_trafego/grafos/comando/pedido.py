"""O pedido estruturado que o LLM preenche a partir da mensagem do gestor (seção 7.2).

O LLM não chama ferramentas nem decide o caminho: só preenche este formulário. O código
valida, resolve a conta e o objeto, confere permissão e escolhe o que rodar. Assim o
caminho de cada pedido é previsível e os evals medem uma coisa só: se o formulário saiu
certo.

Pedidos de alteração (`alterar`) viram proposta com confirmação por botão
(escrita/ajustes.py); o LLM só diz qual ação, em qual objeto e com qual valor.
"""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class TipoPedido(StrEnum):
    VISAO_GERAL = "visao_geral"  # "como estão minhas contas?" (carteira inteira)
    CONSULTAR = "consultar"  # números de uma conta, campanha, conjunto ou anúncio
    ANALISAR = "analisar"  # o que está bom ou ruim e o que fazer (usa as metas)
    CAUSA = "causa"  # "por que o custo subiu?"
    LISTAR_ENSINAMENTOS = "listar_ensinamentos"  # "o que eu já te falei da Clínica X?"
    ENSINAR = "ensinar"  # contexto ou preferência sobre a conta ou o cliente
    PROTEGER = "proteger"  # "não mexe no anúncio X"
    OPINIAO = "opiniao"  # concorda ou discorda de uma sugestão da IA
    CORRIGIR = "corrigir"  # "esse resultado não é venda"
    VENDA = "venda"  # "fechei 3 vendas da campanha Abadás"
    VERBA = "verba"  # "a verba da conta X é 5 mil por mês", "meta de 40 consultas no mês"
    ALTERAR = "alterar"  # pausar, reativar, mudar verba, duplicar (com confirmação)
    MUDAR_MODO = "mudar_modo"  # "modo direto", "pode me explicar mais"
    AJUDA = "ajuda"  # "o que você faz?"
    CONVERSA = "conversa"  # saudação, agradecimento, assunto fora de tráfego


TIPOS_COM_CONTA = {
    TipoPedido.CONSULTAR,
    TipoPedido.ANALISAR,
    TipoPedido.CAUSA,
    TipoPedido.LISTAR_ENSINAMENTOS,
    TipoPedido.ENSINAR,
    TipoPedido.PROTEGER,
    TipoPedido.OPINIAO,
    TipoPedido.CORRIGIR,
    TipoPedido.VENDA,
    TipoPedido.VERBA,
    TipoPedido.ALTERAR,
}
TIPOS_QUE_REGISTRAM = {
    TipoPedido.ENSINAR,
    TipoPedido.PROTEGER,
    TipoPedido.OPINIAO,
    TipoPedido.CORRIGIR,
    TipoPedido.VENDA,
    TipoPedido.VERBA,
}


class Pedido(BaseModel):
    """Campos que não se aplicam ao tipo ficam nulos."""

    tipo: TipoPedido
    conta: str | None = Field(
        default=None,
        description="Código da conta (ex.: 'c2') da lista CONTAS, quando o gestor citou uma "
        "conta ou cliente que está na lista ou quando a conversa deixa claro qual é. Nulo se "
        "não deu para saber.",
    )
    conta_citada: str | None = Field(
        default=None,
        description="Nome de conta ou cliente do jeito que o gestor escreveu, quando ele "
        "citou um que NÃO está na lista CONTAS. Nulo caso contrário.",
    )
    objeto: str | None = Field(
        default=None,
        description="Nome (ou trecho do nome) da campanha, conjunto ou anúncio citado, do "
        "jeito que o gestor escreveu. Nulo se ele falou da conta inteira.",
    )
    periodo_dias: int | None = Field(
        default=None,
        description="Janela em dias quando o gestor pediu ('hoje'=1, 'ontem'=1, 'semana'=7, "
        "'mês'=30, 'últimos 14 dias'=14). Nulo se não disse.",
    )
    texto: str | None = Field(
        default=None,
        description="Para ensinar, proteger, opinião e corrigir: o que o gestor quer que fique "
        "registrado, em uma frase na voz dele. Para alterar: a alteração pedida, resumida.",
    )
    ate: str | None = Field(
        default=None, description="Data limite no formato DD/MM/AAAA, se o gestor deu uma."
    )
    do_cliente: bool = Field(
        default=False,
        description="True quando o ensinamento vale para o cliente todo (marca, tom, "
        "público), e não só para esta conta de anúncio.",
    )
    sugestao: (
        Literal["pausar", "aumentar_orcamento", "reduzir_orcamento", "pedido_criativo"] | None
    ) = Field(default=None, description="Para opinião: o tipo de sugestão comentada.")
    decisao: Literal["concorda", "discorda", "ajusta"] | None = Field(
        default=None, description="Para opinião: o que o gestor achou da sugestão."
    )
    quantidade: int | None = Field(
        default=None,
        description="Para venda: quantas vendas. Para verba: a meta de resultados do mês, se "
        "o gestor deu.",
    )
    valor: float | None = Field(
        default=None,
        description="Para venda: valor total em reais. Para verba: a verba do mês em reais "
        "('5 mil' = 5000), se o gestor deu.",
    )
    data: str | None = Field(
        default=None, description="Para venda: data no formato DD/MM/AAAA, se informada."
    )
    acao: Literal["pausar", "reativar", "orcamento", "duplicar"] | None = Field(
        default=None,
        description="Para alterar: pausar, reativar (ativar de novo), orcamento (mudar a "
        "verba diária) ou duplicar. Nulo para outras mudanças (criar campanha, trocar "
        "público).",
    )
    orcamento_valor: float | None = Field(
        default=None, description="Para alterar orçamento: o novo valor diário em reais."
    )
    orcamento_percentual: float | None = Field(
        default=None,
        description="Para alterar orçamento em porcentagem: 20 para subir 20%, -15 para "
        "reduzir 15%.",
    )
    modo: Literal["mentor", "direto"] | None = Field(
        default=None,
        description="Para mudar_modo: 'direto' (respostas curtas) ou 'mentor' (com o porquê).",
    )
