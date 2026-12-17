from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMRecusou(Exception):
    """O modelo (e o fallback, se houver) recusou responder."""


class FormatoInvalido(Exception):
    """O modelo não devolveu o formato pedido, nem depois das novas tentativas."""


@dataclass(frozen=True)
class RespostaLLM:
    texto: str
    modelo: str
    tokens_entrada: int
    tokens_saida: int


@dataclass(frozen=True)
class ChamadaFerramenta:
    nome: str
    entrada: dict[str, Any]
    resultado: str


@dataclass
class RespostaAgente:
    texto: str
    chamadas: list[ChamadaFerramenta] = field(default_factory=list)


# A ferramenta devolve texto ou blocos de conteúdo (texto e imagem) para o modelo.
Executor = Callable[[str, dict[str, Any]], Awaitable[str | list[dict[str, Any]]]]


class LLM(Protocol):
    async def gerar(
        self,
        mensagens: list[dict[str, Any]],
        *,
        system: str | None = None,
        max_tokens: int = 16000,
    ) -> RespostaLLM: ...

    async def estruturar(
        self,
        mensagens: list[dict[str, Any]],
        formato: type[T],
        *,
        system: str | None = None,
        rapido: bool = False,
        max_tokens: int = 8000,
    ) -> T: ...

    async def agir(
        self,
        mensagens: list[dict[str, Any]],
        *,
        system: str,
        ferramentas: list[dict[str, Any]],
        executar: Executor,
        max_rodadas: int = 10,
        max_tokens: int = 4000,
    ) -> RespostaAgente: ...
