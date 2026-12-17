"""Estado do Grafo de Comando (ARQUITETURA.md, seção 7.2) e a saída para os canais."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, TypedDict

from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.conhecimento import BaseConhecimento
from agente_trafego.db.models import ContaAnuncio, Conversa, Usuario
from agente_trafego.grafos.comando.ferramentas import Dados
from agente_trafego.grafos.comando.pedido import Pedido
from agente_trafego.llm.base import LLM


@dataclass(frozen=True)
class Botao:
    id: str
    titulo: str  # o WhatsApp corta em 20 caracteres


@dataclass
class Saida:
    """O que volta para o canal: textos curtos e, opcionalmente, até 3 botões."""

    textos: list[str]
    botoes: list[Botao] = field(default_factory=list)
    link: tuple[str, str] | None = None  # (rótulo do botão, URL) na última mensagem
    # Botões por mensagem (resumo da manhã: cada item com os seus). Vence `botoes`.
    botoes_por_texto: list[list[Botao]] | None = None


class EstadoComando(TypedDict, total=False):
    # entrada (o Grafo de Entrada preenche)
    session: AsyncSession
    usuario: Usuario
    conversa: Conversa
    agora: datetime
    texto: str
    historico: list[dict[str, str]]
    llm: LLM
    base: BaseConhecimento
    usar_rascunhos: bool
    ctx: Any  # Contexto do canal (dependências de escrita); None nos testes antigos
    pedido_pronto: Pedido | None  # resposta a uma pergunta: pula a interpretação
    # trabalho
    contas: list[ContaAnuncio]
    pedido: Pedido | None
    sem_formulario: bool  # a interpretação falhou; o copiloto responde mesmo assim
    conta: ContaAnuncio | None
    objeto: dict[str, Any] | None  # {"externo_id", "nome", "tipo"}
    dados: Dados | None
    # resultado
    saida: Saida | None
