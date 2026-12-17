"""Bloco de contexto que todo nó com LLM recebe sobre uma conta (ARQUITETURA.md, seção 10.2).

Python puro: recebe o que já foi lido do banco e da base de conhecimento e devolve um
texto com tamanho máximo fixo, para controlar custo. Quando não cabe tudo, entra primeiro
o que mais muda a resposta:

1. o que o gestor mandou respeitar (proteções e correções);
2. a ficha do cliente (e a linha editorial, quando o nó escreve texto de anúncio);
3. o contexto e as preferências que o gestor deu, dos mais recentes para os mais antigos;
4. as últimas opiniões dele sobre sugestões;
5. as vendas informadas;
6. os itens da base de conhecimento relevantes, na ordem da busca.

Nenhum item é cortado no meio: ou entra inteiro, ou fica de fora e conta em `omitidos`.
"""

from dataclasses import dataclass, field
from datetime import datetime

from agente_trafego.conhecimento import Item
from agente_trafego.memoria.ficha import FichaCliente

TAMANHO_MAXIMO = 6000  # caracteres (~1.500 tokens)


@dataclass(frozen=True)
class BlocoContexto:
    texto: str
    itens_conhecimento: tuple[str, ...]  # ids citáveis que entraram
    omitidos: int
    versao_conhecimento: str | None = None


@dataclass
class _Montador:
    maximo: int
    partes: list[str] = field(default_factory=list)
    tamanho: int = 0
    omitidos: int = 0

    def cabe(self, texto: str) -> bool:
        extra = len(texto) + (1 if self.partes else 0)
        if self.tamanho + extra > self.maximo:
            self.omitidos += 1
            return False
        self.partes.append(texto)
        self.tamanho += extra
        return True

    def secao(self, titulo: str, linhas: list[str]) -> list[bool]:
        """Título só entra se ao menos a primeira linha couber junto."""
        if not linhas:
            return []
        if not self.cabe(f"## {titulo}\n{linhas[0]}"):
            self.omitidos += len(linhas) - 1
            return [False] * len(linhas)
        return [True] + [self.cabe(linha) for linha in linhas[1:]]


def _data(d: datetime | None) -> str:
    return f" (até {d:%d/%m/%Y})" if d else ""


def _ficha(ficha: FichaCliente, com_linha_editorial: bool) -> list[str]:
    dados = ficha.model_dump(exclude_none=True, exclude_defaults=True, mode="json")
    editorial = dados.pop("linha_editorial", None)
    linhas = [f"- {k.replace('_', ' ')}: {v}" for k, v in dados.items()]
    if com_linha_editorial and editorial:
        linhas += [f"- linha editorial, {k.replace('_', ' ')}: {v}" for k, v in editorial.items()]
    return linhas


def montar_contexto(
    *,
    ficha: FichaCliente | None = None,
    fatos=(),
    opinioes=(),
    vendas=(),
    itens: list[Item] | tuple[Item, ...] = (),
    versao_conhecimento: str | None = None,
    com_linha_editorial: bool = False,
    maximo: int = TAMANHO_MAXIMO,
) -> BlocoContexto:
    m = _Montador(maximo)

    def tipo(f) -> str:
        return getattr(f.tipo, "value", f.tipo)

    obrigatorios = [f for f in fatos if tipo(f) in ("protecao", "correcao")]
    m.secao("O gestor pediu para respeitar", [
        f"- [{tipo(f)}] {f.texto}" + (f" (objeto {f.objeto_externo_id})" if f.objeto_externo_id
                                       else "") + _data(f.valido_ate)
        for f in obrigatorios
    ])  # fmt: skip
    if ficha is not None:
        m.secao("Ficha do cliente", _ficha(ficha, com_linha_editorial))
    demais = sorted((f for f in fatos if tipo(f) not in ("protecao", "correcao")),
                    key=lambda f: f.criado_em, reverse=True)  # fmt: skip
    m.secao(
        "O que o gestor contou", [f"- [{tipo(f)}] {f.texto}{_data(f.valido_ate)}" for f in demais]
    )
    recentes = sorted(opinioes, key=lambda o: o.criado_em, reverse=True)[:10]
    m.secao("Opiniões recentes do gestor sobre sugestões", [
        f"- {getattr(o.decisao, 'value', o.decisao)} de {o.tipo_sugestao}"
        + (f" em {o.objeto_externo_id}" if o.objeto_externo_id else "") + f": {o.motivo}"
        for o in recentes
    ])  # fmt: skip
    m.secao("Vendas informadas", [
        f"- {v.data:%d/%m}: {v.quantidade} venda(s)"
        + (f", R$ {v.valor}" if v.valor is not None else "")
        + (f", campanha {v.campanha_externo_id}" if v.campanha_externo_id else "")
        for v in sorted(vendas, key=lambda v: v.data, reverse=True)
    ])  # fmt: skip
    entrou = m.secao("Método (cite os ids)", [i.texto() for i in itens])
    citaveis = tuple(i.id for i, ok in zip(itens, entrou, strict=True) if ok)
    return BlocoContexto("\n".join(m.partes), citaveis, m.omitidos, versao_conhecimento)
