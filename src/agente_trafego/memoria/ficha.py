"""Ficha do cliente: os dados estruturados da memória (ARQUITETURA.md, seção 10.1).

É o primeiro bloco do contexto que todo nó com LLM recebe sobre um cliente. Fica em
`clientes.ficha` (jsonb) e só é gravada depois de validada por este modelo. A linha
editorial é o que o módulo de copy segue para escrever na voz da marca.
"""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class LinhaEditorial(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    tom_de_voz: str | None = None
    palavras_que_usa: list[str] = Field(default_factory=list)
    palavras_que_evita: list[str] = Field(default_factory=list)
    promessas_permitidas: list[str] = Field(default_factory=list)
    promessas_proibidas: list[str] = Field(default_factory=list)
    exemplos_aprovados: list[str] = Field(default_factory=list)


class FichaCliente(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    nicho: str | None = None
    oferta: str | None = None
    diferenciais: str | None = None
    ticket_medio: Decimal | None = Field(default=None, gt=0)
    margem: Decimal | None = Field(default=None, gt=0, le=1)  # 0,35 = 35%
    publico: str | None = None
    regiao: str | None = None
    metas: str | None = None
    # O que conta como conversão (lead, compra, mensagem iniciada etc., seção 8.1).
    conversao_principal: str | None = None
    # Como o lead vira venda (ex.: "conversa no WhatsApp, orçamento, fechamento em 3 dias").
    processo_comercial: str | None = None
    sazonalidade: str | None = None
    linha_editorial: LinhaEditorial = Field(default_factory=LinhaEditorial)
