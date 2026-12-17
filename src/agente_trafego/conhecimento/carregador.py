"""Carregador e busca da base de conhecimento (ARQUITETURA.md, seção 10.3).

Formato de um playbook (`conhecimento/playbooks/<nome>.md`):

    ---
    prefixo: DIAG
    titulo: Diagnóstico de conta
    versao: 1
    status: rascunho            # rascunho | aprovado
    revisado_por:               # preenchido na aprovação
    revisado_em:
    ---
    # Diagnóstico de conta
    Texto livre de abertura.

    ## DIAG-01 Título do item
    Etiquetas: rastreamento, inicio

    ### Quando se aplica
    ...
    ### O que fazer
    ...
    ### Por quê
    ...
    ### Números de referência      (opcional)
    ...
    ### Como explicar ao gestor
    ...
    ### Fontes                     (opcional; uma URL por linha)
    - https://...

Regras de validação: prefixo em maiúsculas; id de cada item no formato PREFIXO-NN e único
na base; as quatro seções obrigatórias presentes e não vazias; nenhuma seção desconhecida;
playbook aprovado precisa de revisor e data. A versão da base é o hash do conteúdo, para
cada resposta registrar com qual base foi dada.
"""

import hashlib
import re
from dataclasses import dataclass, field, fields
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from agente_trafego.decisao.estrutura import LimitesEstrutura
from agente_trafego.decisao.rastreamento import LimitesRastreamento

PASTA_PADRAO = Path(__file__).resolve().parents[3] / "conhecimento"

SECOES = {
    "quando se aplica": "quando",
    "o que fazer": "o_que_fazer",
    "por quê": "por_que",
    "números de referência": "numeros",
    "como explicar ao gestor": "como_explicar",
    "fontes": "fontes",
}
OBRIGATORIAS = ("quando", "o_que_fazer", "por_que", "como_explicar")
RE_ITEM = re.compile(r"^## ([A-Z]{2,6}-\d{2}) (.+)$", re.MULTILINE)
RE_SECAO = re.compile(r"^### (.+)$", re.MULTILINE)
RE_URL = re.compile(r"https?://\S+")


class ErroBase(ValueError):
    """Base de conhecimento malformada. A mensagem diz o arquivo e o item."""


class Cabecalho(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prefixo: str = Field(pattern=r"^[A-Z]{2,6}$")
    titulo: str = Field(min_length=3)
    versao: int = Field(ge=1)
    status: Literal["rascunho", "aprovado"]
    revisado_por: str | None = None
    revisado_em: date | None = None


@dataclass(frozen=True)
class Item:
    id: str
    titulo: str
    playbook: str
    etiquetas: tuple[str, ...]
    quando: str
    o_que_fazer: str
    por_que: str
    como_explicar: str
    numeros: str | None = None
    fontes: tuple[str, ...] = ()
    aprovado: bool = False

    def texto(self) -> str:
        partes = [f"[{self.id}] {self.titulo}", f"Quando: {self.quando}",
                  f"O que fazer: {self.o_que_fazer}", f"Por quê: {self.por_que}"]  # fmt: skip
        if self.numeros:
            partes.append(f"Números: {self.numeros}")
        return "\n".join(partes)


@dataclass(frozen=True)
class Playbook:
    nome: str
    cabecalho: Cabecalho
    itens: tuple[Item, ...]


class _Rastreamento(BaseModel):
    model_config = ConfigDict(extra="forbid")
    qualidade_minima: Decimal
    queda_brusca: float = Field(gt=0, lt=1)
    queda_equivalente: float = Field(gt=0, lt=1)
    divergencia_vendas: float = Field(gt=0, lt=1)
    taxa_lead_suspeito: float = Field(gt=0, lt=1)


class _Estrutura(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversoes_semana_aprendizado: int = Field(gt=0)
    conjuntos_para_fragmentar: int = Field(gt=1)
    similaridade_sobreposicao: float = Field(gt=0, le=1)
    anuncios_min: int = Field(ge=1)
    anuncios_max: int = Field(ge=1)
    verba_dia_por_anuncio_em_cpas: Decimal = Field(gt=0)
    alteracoes_repetidas: int = Field(ge=1)


class _Arquivo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    versao: int = Field(ge=1)
    rastreamento: _Rastreamento
    estrutura: _Estrutura
    fontes: dict[str, list[str]] = Field(default_factory=dict)

    @field_validator("fontes")
    @classmethod
    def _urls(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        for chave, urls in v.items():
            for u in urls:
                if not RE_URL.fullmatch(u):
                    raise ValueError(f"fonte de {chave} não é URL: {u}")
        return v


@dataclass(frozen=True)
class Referencias:
    """Números de referência do motor, já nos tipos que o motor usa."""

    versao: int
    rastreamento: LimitesRastreamento
    estrutura: LimitesEstrutura
    fontes: dict[str, list[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class BaseConhecimento:
    playbooks: tuple[Playbook, ...]
    referencias: Referencias
    versao: str  # hash curto do conteúdo

    def itens(self, *, apenas_aprovados: bool = True) -> list[Item]:
        return [i for p in self.playbooks for i in p.itens if i.aprovado or not apenas_aprovados]

    def item(self, id_: str) -> Item | None:
        return next((i for i in self.itens(apenas_aprovados=False) if i.id == id_.upper()), None)

    def buscar(
        self,
        *,
        etiquetas: set[str] | None = None,
        playbook: str | None = None,
        apenas_aprovados: bool = True,
    ) -> list[Item]:
        """Itens que têm alguma das etiquetas (ou todos, sem etiquetas), mais etiquetas em
        comum primeiro; empate pela ordem do id."""
        alvo = {e.lower() for e in etiquetas or set()}
        achados = []
        for i in self.itens(apenas_aprovados=apenas_aprovados):
            if playbook and i.playbook != playbook.upper():
                continue
            comuns = len(alvo & set(i.etiquetas))
            if alvo and not comuns:
                continue
            achados.append((-comuns, i.id, i))
        return [i for *_, i in sorted(achados)]


def _secoes(corpo: str, onde: str) -> dict[str, str]:
    partes = RE_SECAO.split(corpo)
    saida: dict[str, str] = {}
    for nome, texto in zip(partes[1::2], partes[2::2], strict=True):
        chave = SECOES.get(nome.strip().lower())
        if chave is None:
            raise ErroBase(f"{onde}: seção desconhecida '### {nome.strip()}'")
        if chave in saida:
            raise ErroBase(f"{onde}: seção '{nome.strip()}' repetida")
        saida[chave] = texto.strip()
    for chave in OBRIGATORIAS:
        if not saida.get(chave):
            nome = next(k for k, v in SECOES.items() if v == chave)
            raise ErroBase(f"{onde}: falta a seção '### {nome.capitalize()}' ou está vazia")
    return saida


def _playbook(caminho: Path) -> Playbook:
    texto = caminho.read_text(encoding="utf-8")
    if not texto.startswith("---\n"):
        raise ErroBase(f"{caminho.name}: falta o cabeçalho entre '---'")
    try:
        _, bruto, corpo = texto.split("---\n", 2)
        cab = Cabecalho(**(yaml.safe_load(bruto) or {}))
    except (ValueError, ValidationError, yaml.YAMLError) as e:
        raise ErroBase(f"{caminho.name}: cabeçalho inválido: {e}") from e
    if cab.status == "aprovado" and not (cab.revisado_por and cab.revisado_em):
        raise ErroBase(f"{caminho.name}: aprovado precisa de revisado_por e revisado_em")
    blocos = RE_ITEM.split(corpo)
    if len(blocos) < 4:
        raise ErroBase(f"{caminho.name}: nenhum item '## {cab.prefixo}-01 Título'")
    itens = []
    for id_, titulo, conteudo in zip(blocos[1::3], blocos[2::3], blocos[3::3], strict=True):
        onde = f"{caminho.name} {id_}"
        if not id_.startswith(cab.prefixo + "-"):
            raise ErroBase(f"{onde}: id precisa começar com {cab.prefixo}-")
        primeira, _, resto = conteudo.strip().partition("\n")
        if not primeira.lower().startswith("etiquetas:"):
            raise ErroBase(f"{onde}: a primeira linha do item precisa ser 'Etiquetas: ...'")
        etiquetas = tuple(
            e.strip().lower() for e in primeira.split(":", 1)[1].split(",") if e.strip()
        )
        if not etiquetas:
            raise ErroBase(f"{onde}: informe pelo menos uma etiqueta")
        s = _secoes(resto, onde)
        fontes = tuple(RE_URL.findall(s.get("fontes", "")))
        if "fontes" in s and not fontes:
            raise ErroBase(f"{onde}: a seção Fontes não tem nenhuma URL")
        itens.append(Item(id=id_, titulo=titulo.strip(), playbook=cab.prefixo, etiquetas=etiquetas,
                          quando=s["quando"], o_que_fazer=s["o_que_fazer"], por_que=s["por_que"],
                          como_explicar=s["como_explicar"], numeros=s.get("numeros"),
                          fontes=fontes, aprovado=cab.status == "aprovado"))  # fmt: skip
    return Playbook(caminho.stem, cab, tuple(itens))


def _referencias(caminho: Path) -> Referencias:
    try:
        arq = _Arquivo(**(yaml.safe_load(caminho.read_text(encoding="utf-8")) or {}))
    except (ValidationError, yaml.YAMLError, TypeError) as e:
        raise ErroBase(f"{caminho.name}: {e}") from e
    if arq.estrutura.anuncios_min > arq.estrutura.anuncios_max:
        raise ErroBase(f"{caminho.name}: anuncios_min maior que anuncios_max")
    # Toda referência do motor precisa estar no arquivo (e nada a mais).
    for nome, classe, bloco in (("rastreamento", LimitesRastreamento, arq.rastreamento),
                                ("estrutura", LimitesEstrutura, arq.estrutura)):  # fmt: skip
        esperado = {f.name for f in fields(classe)}
        if set(type(bloco).model_fields) != esperado:
            raise ErroBase(f"{caminho.name}: '{nome}' não cobre os campos {sorted(esperado)}")
    return Referencias(
        versao=arq.versao,
        rastreamento=LimitesRastreamento(**arq.rastreamento.model_dump()),
        estrutura=LimitesEstrutura(**arq.estrutura.model_dump()),
        fontes=arq.fontes,
    )


def carregar_base(pasta: Path | None = None) -> BaseConhecimento:
    pasta = Path(pasta or PASTA_PADRAO)
    ref = pasta / "referencias.yaml"
    if not ref.exists():
        raise ErroBase(f"falta {ref}")
    arquivos = sorted((pasta / "playbooks").glob("*.md"))
    playbooks = tuple(_playbook(a) for a in arquivos)
    vistos: dict[str, str] = {}
    prefixos: dict[str, str] = {}
    for p in playbooks:
        if p.cabecalho.prefixo in prefixos:
            raise ErroBase(f"prefixo {p.cabecalho.prefixo} repetido em {p.nome} e "
                           f"{prefixos[p.cabecalho.prefixo]}")  # fmt: skip
        prefixos[p.cabecalho.prefixo] = p.nome
        for i in p.itens:
            if i.id in vistos:
                raise ErroBase(f"item {i.id} repetido em {p.nome} e {vistos[i.id]}")
            vistos[i.id] = p.nome
    h = hashlib.sha256()
    for a in [ref, *arquivos]:
        h.update(a.name.encode())
        h.update(a.read_bytes())
    return BaseConhecimento(playbooks, _referencias(ref), h.hexdigest()[:12])
