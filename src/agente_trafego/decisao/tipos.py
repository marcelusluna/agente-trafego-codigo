"""Entrada e saída do motor de decisão (ARQUITETURA.md, seção 8).

O motor não conhece banco nem plataforma: recebe `DadosConta`, montado por
`db/leitura_decisao.py`, e devolve classificações, ações e achados. Dinheiro é sempre
`Decimal` (seção 8.6, item 7); taxas e probabilidades são `float`.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

ZERO = Decimal(0)
CENTAVO = Decimal("0.01")


class Tipo(StrEnum):
    CAMPANHA = "campanha"
    CONJUNTO = "conjunto"
    ANUNCIO = "anuncio"


@dataclass(frozen=True)
class Objeto:
    """Campanha, conjunto ou anúncio no momento da decisão.

    `ativo` é o status efetivo: um anúncio ativo dentro de conjunto pausado não está
    ativo. `orcamento` só existe onde a verba mora (campanha CBO ou conjunto ABO).
    `orcamento_24h_atras` vem do histórico de alterações (seção 8.6, item 3).
    """

    id: str
    tipo: Tipo
    nome: str
    pai_id: str | None = None
    ativo: bool = False
    arquivado: bool = False
    orcamento: Decimal | None = None
    orcamento_24h_atras: Decimal | None = None
    em_aprendizado: bool = False
    ultimo_ajuste: datetime | None = None
    evento_otimizacao: str | None = None
    evento_pixel_otimizado: str | None = None  # ex.: PURCHASE, LEAD (objeto promovido)
    objetivo: str | None = None
    publico: Mapping[str, Any] = field(default_factory=dict)
    url_destino: str | None = None


@dataclass(frozen=True)
class LinhaDia:
    """Números de um anúncio em um dia. `conversoes` já é o evento de conversão da
    conta (seção 8.1); `acoes` traz todas as ações do funil."""

    anuncio_id: str
    conjunto_id: str
    campanha_id: str
    data: date
    gasto: Decimal = ZERO
    impressoes: int = 0
    alcance: int = 0
    cliques: int = 0
    cliques_link: int = 0
    conversoes: Decimal = ZERO
    receita: Decimal = ZERO
    acoes: Mapping[str, Decimal] = field(default_factory=dict)


@dataclass(frozen=True)
class Alteracao:
    """Entrada do histórico de atividades da conta."""

    objeto_id: str | None
    tipo: str
    ocorrida_em: datetime
    autor: str | None = None
    app: str | None = None


@dataclass(frozen=True)
class SinalDia:
    """Eventos de um pixel em um dia. `origem` é "todas", "navegador" ou "servidor"."""

    data: date
    pixel_id: str
    evento: str
    origem: str
    quantidade: int
    qualidade_correspondencia: Decimal | None = None


@dataclass(frozen=True)
class EstadoConta:
    ativa: bool
    gasto_mes: Decimal
    dias_restantes_mes: int  # incluindo hoje
    problema_pagamento: bool = False


@dataclass(frozen=True)
class RestricaoGestor:
    """O que o gestor pediu e o motor respeita (seção 10.4).

    `tipo_acao` vazio é proteção: nenhuma ação no objeto nem nos filhos, e nenhuma pausa
    nos pais (pausar o pai pararia o objeto protegido). Com `tipo_acao` ("pausar",
    "aumentar_orcamento", "reduzir_orcamento", "pedido_criativo") é discordância: aquela
    sugestão não se repete naquele objeto. A validade já foi aplicada por quem monta.
    """

    objeto_id: str
    motivo: str
    tipo_acao: str | None = None


@dataclass(frozen=True)
class DadosConta:
    hoje: date
    agora: datetime
    estado: EstadoConta
    objetos: tuple[Objeto, ...]
    dias: tuple[LinhaDia, ...]
    alteracoes: tuple[Alteracao, ...] = ()
    sinais: tuple[SinalDia, ...] = ()
    evento_conversao: str | None = None
    restricoes: tuple[RestricaoGestor, ...] = ()

    def __post_init__(self) -> None:
        # Ordem canônica: o motor dá o mesmo resultado qualquer que seja a ordem de entrada.
        ordens = {
            "objetos": lambda o: o.id,
            "dias": lambda d: (d.data, d.anuncio_id),
            "alteracoes": lambda a: (a.ocorrida_em, a.objeto_id or "", a.tipo),
            "sinais": lambda s: (s.data, s.pixel_id, s.evento, s.origem),
            "restricoes": lambda r: (r.objeto_id, r.tipo_acao or "", r.motivo),
        }
        for campo, chave in ordens.items():
            object.__setattr__(self, campo, tuple(sorted(getattr(self, campo), key=chave)))
        object.__setattr__(self, "_indice", {o.id: o for o in self.objetos})

    def objeto(self, id_: str) -> Objeto | None:
        return self._indice.get(id_)

    def filhos(self, id_: str) -> list[Objeto]:
        return [o for o in self.objetos if o.pai_id == id_]


class Gravidade(StrEnum):
    CRITICO = "critico"
    IMPORTANTE = "importante"
    SEM_DADOS = "sem_dados"


@dataclass(frozen=True)
class Achado:
    """Resultado de uma checagem de rastreamento (8.9) ou de estrutura (8.10)."""

    codigo: str
    gravidade: Gravidade
    titulo: str
    objetos: tuple[str, ...] = ()
    evidencia: Mapping[str, Any] = field(default_factory=dict)
