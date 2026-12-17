"""Contrato único das plataformas de anúncio (ARQUITETURA.md, seção 11).

Os grafos, o motor de decisão e a coleta só conhecem esta interface e os tipos abaixo,
nunca o SDK de uma plataforma. A Meta implementa em `integracoes/meta/cliente.py`; o
Google Ads entra na fase 2 implementando o mesmo contrato.

Valores em dinheiro já chegam na unidade da moeda da conta (reais, não centavos): a
conversão de centavos é responsabilidade de cada implementação.
"""

import enum
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable


class TipoObjeto(enum.StrEnum):
    CAMPANHA = "campanha"
    CONJUNTO = "conjunto"
    ANUNCIO = "anuncio"


class StatusObjeto(enum.StrEnum):
    """Status que a plataforma aceita receber numa alteração. A leitura guarda o status
    efetivo da plataforma como texto (ex.: `campaign_paused`), que é mais rico."""

    ATIVO = "ativo"
    PAUSADO = "pausado"


@dataclass(frozen=True)
class ObjetoRef:
    """Endereço de um objeto numa plataforma: tipo e id externo."""

    tipo: TipoObjeto
    externo_id: str


@dataclass(frozen=True)
class ContaPlataforma:
    externo_id: str  # sem prefixo (ex.: 123 e não act_123)
    nome: str
    moeda: str
    fuso: str
    situacao: str  # valor de StatusConta


@dataclass(frozen=True)
class ObjetoAnuncioDados:
    """Campanha, conjunto ou anúncio como a plataforma descreve.

    `detalhes` guarda o que os módulos seguintes usam e não cabe nas colunas: objetivo,
    evento de otimização, janela de atribuição, público, URL de destino, fase de
    aprendizado (seção 11.1, item 7).
    """

    tipo: TipoObjeto
    externo_id: str
    pai_externo_id: str | None
    nome: str
    status: str
    orcamento: Decimal | None = None  # diário ou vitalício, ver detalhes["tipo_orcamento"]
    detalhes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CriativoDados:
    anuncio_externo_id: str
    criativo_externo_id: str | None
    texto_principal: str | None
    titulo: str | None
    descricao: str | None
    chamada: str | None
    tipo_midia: str | None
    midia_ref: str | None


@dataclass(frozen=True)
class EstruturaConta:
    objetos: list[ObjetoAnuncioDados]
    criativos: list[CriativoDados]


@dataclass(frozen=True)
class MetricaDiaria:
    """Métricas de um anúncio em um dia, com as ações do funil em `acoes`.

    `conversoes` e `receita` seguem a conversão principal (compra, depois lead, depois
    conversa iniciada); `acoes` guarda todas as ações e valores para o motor recalcular
    pela meta de cada conta.
    """

    anuncio_externo_id: str
    data: date
    gasto: Decimal
    impressoes: int
    alcance: int
    cliques: int
    cliques_link: int
    conversoes: Decimal
    receita: Decimal
    acoes: dict[str, Any]
    # Nomes e pais, para registrar anúncios que já não aparecem na estrutura (apagados).
    conjunto_externo_id: str | None = None
    campanha_externo_id: str | None = None
    nomes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SinalRastreamento:
    """Quantidade de eventos de um pixel/conjunto de dados num dia, por origem."""

    data: date
    pixel_id: str
    evento: str  # "*" quando a contagem é por origem, sem quebra por evento
    origem: str  # "todas", "navegador", "servidor"...
    quantidade: int
    qualidade_correspondencia: Decimal | None = None


@dataclass(frozen=True)
class AlteracaoConta:
    """Uma entrada do histórico de atividades da conta (quem mudou o quê e quando)."""

    externo_id: str  # estável: a mesma atividade gera sempre o mesmo id
    autor: str | None
    tipo: str
    detalhe: dict[str, Any]
    ocorrida_em: datetime


@dataclass(frozen=True)
class RelevanciaAnuncio:
    """Notas de relevância de um anúncio no período, comparadas aos concorrentes.

    Valores da Meta: ABOVE_AVERAGE, AVERAGE, BELOW_AVERAGE_35/20/10 (entre os 35%, 20% ou
    10% piores) ou UNKNOWN (volume insuficiente para a Meta dar nota)."""

    anuncio_externo_id: str
    inicio: date
    fim: date
    qualidade: str | None
    engajamento: str | None
    conversao: str | None
    impressoes: int = 0


@dataclass(frozen=True)
class MetricaSegmentada:
    """Resultado de uma campanha num período, quebrado por uma dimensão (idade e gênero,
    posicionamento, região ou horário)."""

    campanha_externo_id: str
    dimensao: str  # "idade_genero", "posicionamento", "regiao", "horario"
    valor: str  # ex.: "25-34 · mulheres", "instagram · reels", "Espírito Santo", "14h"
    inicio: date
    fim: date
    gasto: Decimal
    impressoes: int
    cliques_link: int
    resultados: Decimal | None  # None quando a Meta não informa o resultado
    indicador: str | None  # tipo do resultado (ex.: actions:...conversation_started_7d)


@runtime_checkable
class PlataformaAnuncios(Protocol):
    async def listar_contas(self) -> list[ContaPlataforma]: ...

    async def estrutura(self, conta_id: str) -> EstruturaConta: ...

    async def metricas_diarias(
        self, conta_id: str, inicio: date, fim: date
    ) -> list[MetricaDiaria]: ...

    async def sinais_rastreamento(
        self, conta_id: str, inicio: date, fim: date
    ) -> list[SinalRastreamento]: ...

    async def historico_alteracoes(
        self, conta_id: str, inicio: datetime, fim: datetime
    ) -> list[AlteracaoConta]: ...

    async def relevancia_anuncios(
        self, conta_id: str, inicio: date, fim: date
    ) -> list[RelevanciaAnuncio]: ...

    async def quebras(self, conta_id: str, inicio: date, fim: date) -> list[MetricaSegmentada]: ...

    async def ler_objeto(self, ref: ObjetoRef) -> dict[str, Any]: ...

    async def saude_conta(self, conta_id: str) -> dict[str, Any]: ...

    async def alterar_orcamento(self, ref: ObjetoRef, novo_valor: Decimal) -> dict[str, Any]: ...

    async def alterar_status(self, ref: ObjetoRef, status: StatusObjeto) -> dict[str, Any]: ...

    async def subir_criativo(self, conta_id: str, midia: Any, spec: Any) -> dict[str, Any]: ...
