"""Análise que acompanha a subida de um criativo: qual conjunto, qual anúncio de
referência, qual nome e o que o gestor precisa saber antes de confirmar.

Funções puras sobre `DadosConta` (o mesmo retrato da conta que o motor de decisão usa),
para serem testadas sem banco e sem Meta.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from agente_trafego.decisao.metricas import Totais, agregar, janela
from agente_trafego.decisao.tipos import DadosConta, Objeto, Tipo
from agente_trafego.grafos.comando.numeros import reais

DIAS_ANALISE = 7
RESULTADOS_MINIMOS = 3  # abaixo disso, custo por resultado é ruído
ANUNCIOS_DEMAIS = 6  # a partir daqui, mais um anúncio dilui a verba do conjunto


@dataclass
class Candidato:
    conjunto: Objeto
    campanha: Objeto | None
    totais: Totais
    anuncios_ativos: list[Objeto] = field(default_factory=list)
    totais_anuncios: dict[str, Totais] = field(default_factory=dict)

    @property
    def cpa(self) -> Decimal | None:
        if not self.totais.conversoes:
            return None
        return self.totais.gasto / self.totais.conversoes

    @property
    def orcamento(self) -> Decimal | None:
        if self.conjunto.orcamento:
            return self.conjunto.orcamento
        return self.campanha.orcamento if self.campanha else None

    def anuncios_por_desempenho(self) -> list[Objeto]:
        """Do melhor para o pior: mais resultados, depois menor custo, depois mais gasto."""

        def chave(o: Objeto):
            t = self.totais_anuncios.get(o.id, Totais())
            cpa = t.gasto / t.conversoes if t.conversoes else Decimal("Infinity")
            return (-t.conversoes, cpa, -t.gasto)

        return sorted(self.anuncios_ativos, key=chave)

    def pior_anuncio(self) -> tuple[Objeto, Totais] | None:
        """O anúncio ativo que mais gastou sem resultado (ou com o pior custo)."""
        com_gasto = [(o, self.totais_anuncios[o.id]) for o in self.anuncios_ativos
                     if o.id in self.totais_anuncios and self.totais_anuncios[o.id].gasto > 0]  # fmt: skip
        if len(com_gasto) < 2:
            return None

        def custo(par):
            _o, t = par
            return t.gasto / t.conversoes if t.conversoes else Decimal("Infinity")

        sem = [p for p in com_gasto if not p[1].conversoes]
        if sem:
            return max(sem, key=lambda p: p[1].gasto)
        return max(com_gasto, key=custo)


def normalizar(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", sem_acento.lower())).strip()


def _palavras(texto: str | None) -> set[str]:
    return {p for p in normalizar(texto or "").split() if len(p) >= 4}


def citados(nomes: list[tuple[str, str]], texto: str | None) -> list[str]:
    """Ids dos nomes que o texto cita (mais palavras em comum vence; empate entra junto)."""
    palavras = _palavras(texto)
    if not palavras:
        return []
    pontos = {i: len(palavras & _palavras(n)) for i, n in nomes}
    melhor = max(pontos.values(), default=0)
    return [i for i, p in pontos.items() if p and p == melhor]


def analisar_conjuntos(dados: DadosConta, termos: str | None = None) -> list[Candidato]:
    """Conjuntos ativos, do melhor para o pior lugar para receber um anúncio novo.

    Se o texto do gestor cita uma campanha ou um conjunto, só eles entram."""
    inicio, fim = janela(dados.hoje, DIAS_ANALISE)
    por_conjunto = agregar(dados.dias, inicio, fim, Tipo.CONJUNTO)
    por_anuncio = agregar(dados.dias, inicio, fim, Tipo.ANUNCIO)
    conjuntos = [o for o in dados.objetos if o.tipo == Tipo.CONJUNTO and o.ativo]
    if termos:
        escolhidos = citados([(o.id, o.nome) for o in conjuntos], termos)
        if not escolhidos:
            campanhas = [o for o in dados.objetos if o.tipo == Tipo.CAMPANHA and o.ativo]
            alvo = set(citados([(o.id, o.nome) for o in campanhas], termos))
            escolhidos = [o.id for o in conjuntos if o.pai_id in alvo]
        if escolhidos:
            conjuntos = [o for o in conjuntos if o.id in escolhidos]
    candidatos = []
    for c in conjuntos:
        ativos = [o for o in dados.filhos(c.id) if o.tipo == Tipo.ANUNCIO and o.ativo]
        candidatos.append(
            Candidato(
                conjunto=c,
                campanha=dados.objeto(c.pai_id) if c.pai_id else None,
                totais=por_conjunto.get(c.id, Totais()),
                anuncios_ativos=ativos,
                totais_anuncios={o.id: por_anuncio[o.id] for o in ativos if o.id in por_anuncio},
            )
        )

    def chave(c: Candidato):
        confiavel = c.totais.conversoes >= RESULTADOS_MINIMOS
        return (not confiavel, c.cpa if confiavel else 0, -c.totais.conversoes, -c.totais.gasto)

    return sorted(candidatos, key=chave)


def cpa_da_conta(dados: DadosConta) -> Decimal | None:
    inicio, fim = janela(dados.hoje, DIAS_ANALISE)
    t = agregar(dados.dias, inicio, fim).get("conta")
    return t.gasto / t.conversoes if t and t.conversoes else None


def rotulo(evento: str | None, plural: bool = False) -> str:
    e = (evento or "").lower()
    for chave, nome in (("messaging", "conversa"), ("lead", "lead"), ("purchase", "compra")):
        if chave in e:
            return nome + ("s" if plural else "")
    return "resultados" if plural else "resultado"


_AD = re.compile(r"^(?P<pre>.*?\bad\s*)(?P<n>\d+)", re.IGNORECASE)


def proximo_nome(
    nomes_conta: list[str],
    nomes_conjunto: list[str],
    tipo: str,
    hoje: date,
    rotulo_base: str | None = None,
) -> str:
    """Segue o padrão de nome da conta: "01 - Ad 16 - ..." vira "01 - Ad 17 - ...".

    O número é o maior da conta mais um, para nunca repetir; o prefixo vem do conjunto.
    `rotulo_base` (o nome de um anúncio antigo do mesmo criativo) troca o "Imagem nova"."""
    rot = rotulo_base or {"video": "Video novo", "post": "Post Instagram"}.get(tipo, "Imagem nova")
    data = f"{hoje:%d/%m/%y}"
    numeros = [m for n in nomes_conta if (m := _AD.match(n))]
    if not numeros:
        return f"{rot} - {data}"
    maior = max(numeros, key=lambda m: int(m["n"]))
    do_conjunto = [m for n in nomes_conjunto if (m := _AD.match(n))]
    pre = (max(do_conjunto, key=lambda m: int(m["n"])) if do_conjunto else maior)["pre"]
    n = str(int(maior["n"]) + 1).zfill(len(maior["n"]))
    return f"{pre}{n} - {rot} - {data}"


_CITACAO_AD = re.compile(r"(?:\b(?P<pre>\d+)\s*-\s*)?\bad\s*(?P<n>\d+)", re.IGNORECASE)


def anuncio_citado(anuncios: list[tuple[str, str]], texto: str | None) -> str | None:
    """Id do anúncio que o gestor citou ("estava como 01 - ad 17 - uniforme"), se for um só.

    Pelo número ("ad 17", com o prefixo "01 -" quando vier) ou, sem número, pelo nome com
    pelo menos duas palavras em comum."""
    if not texto:
        return None
    for m in _CITACAO_AD.finditer(texto):
        achados = []
        for i, nome in anuncios:
            a = _AD.match(nome)
            if not a or int(a["n"]) != int(m["n"]):
                continue
            if m["pre"]:
                pre = re.match(r"\s*(\d+)", a["pre"])
                if not pre or int(pre[1]) != int(m["pre"]):
                    continue
            achados.append(i)
        if len(achados) == 1:
            return achados[0]
    palavras = _palavras(texto)
    pontos = {i: len(palavras & _palavras(n)) for i, n in anuncios}
    melhores = [i for i, p in pontos.items() if p >= 2 and p == max(pontos.values())]
    return melhores[0] if len(melhores) == 1 else None


def rotulo_do_nome(nome: str) -> str | None:
    """ "01 - Ad 17 - uniforme camisa 02" vira "uniforme camisa 02" (o que vem depois do número)."""
    a = _AD.match(nome)
    resto = nome[a.end() :] if a else ""
    resto = re.sub(r"\s*-\s*\d{2}/\d{2}/\d{2,4}\s*$", "", resto).strip(" -")
    return resto or None


@dataclass
class HistoricoCriativo:
    nome: str
    conjunto: str | None
    gasto: Decimal
    resultados: Decimal
    inicio: date | None
    fim: date | None
    cpa_conta: Decimal | None  # média da conta no mesmo período

    @property
    def cpa(self) -> Decimal | None:
        return self.gasto / self.resultados if self.resultados else None

    def veredito(self) -> str:
        """foi_mal, foi_bem, na_media ou sem_dados."""
        if not self.gasto:
            return "sem_dados"
        if self.cpa_conta is None:
            return "na_media"
        if self.cpa is None:
            return "foi_mal" if self.gasto >= 2 * self.cpa_conta else "sem_dados"
        if self.cpa > self.cpa_conta * Decimal("1.2"):
            return "foi_mal"
        if self.resultados >= RESULTADOS_MINIMOS and self.cpa <= self.cpa_conta * Decimal("0.9"):
            return "foi_bem"
        return "na_media"


def alerta_historico(h: HistoricoCriativo, evento: str | None, mesmo_conjunto: bool) -> str:
    """O que um sênior diria antes de subir de novo um criativo que já rodou."""
    nome = f'"{h.nome}"'
    if h.veredito() == "sem_dados":
        return (f"Achei o {nome}, que você citou, mas não tenho números dele no período "
                "que coletei. Sigo com a proposta.")  # fmt: skip
    periodo = f" entre {h.inicio:%d/%m} e {h.fim:%d/%m}" if h.inicio and h.fim else ""
    if h.cpa is not None:
        numeros = (f"gastou {reais(h.gasto)}{periodo}, a {reais(h.cpa)} por {rotulo(evento)} "
                   f"(custo por resultado)")  # fmt: skip
    else:
        numeros = f"gastou {reais(h.gasto)}{periodo} sem nenhum resultado"
    media = f", contra {reais(h.cpa_conta)} na média da conta" if h.cpa_conta else ""
    base = f"Esse criativo já rodou como {nome}: {numeros}{media}."
    veredito = h.veredito()
    if veredito == "foi_mal":
        onde = "no mesmo conjunto" if mesmo_conjunto else "de novo"
        return (f"{base} Subir {onde} com o mesmo texto tende a repetir o resultado. Se for "
                "subir, sugiro trocar o texto ou o conjunto: toca em Ajustar.")  # fmt: skip
    if veredito == "foi_bem":
        return (f"{base} Ele foi bem. Reativar o anúncio antigo no Gerenciador preserva o "
                "histórico dele na Meta; se preferir um anúncio novo, é só confirmar.")  # fmt: skip
    return f"{base} Ficou perto da média."


class SpecInvalida(Exception):
    """O anúncio de referência não tem um formato que dê para copiar."""


_CAMPOS_LINK = ("link", "message", "name", "description", "caption", "call_to_action",
                "page_welcome_message")  # fmt: skip
_CAMPOS_VIDEO = ("message", "title", "link_description", "call_to_action",
                 "page_welcome_message")  # fmt: skip


def montar_spec(
    base: dict[str, Any] | None,
    *,
    image_hash: str | None = None,
    video_id: str | None = None,
    miniatura: str | None = None,
    texto: str | None = None,
) -> dict[str, Any]:
    """Copia página, perfil do Instagram, destino, botão e textos do anúncio de
    referência e troca a mídia (e o texto, se o gestor mandou outro).

    Sem `image_hash` nem `video_id` só valida se a referência é copiável."""
    if not base or not base.get("page_id"):
        raise SpecInvalida("o anúncio de referência não tem página definida")
    if "template_data" in base or (base.get("link_data") or {}).get("child_attachments"):
        raise SpecInvalida("o anúncio de referência é carrossel ou catálogo")
    origem = base.get("link_data") or base.get("video_data")
    if not origem:
        raise SpecInvalida("o anúncio de referência é uma publicação impulsionada")
    cta = dict(origem.get("call_to_action") or {})
    valor = dict(cta.get("value") or {})
    link = origem.get("link") or valor.get("link")
    titulo = origem.get("name") or origem.get("title")
    descricao = origem.get("description") or origem.get("link_description")
    mensagem = texto or origem.get("message")
    spec: dict[str, Any] = {"page_id": base["page_id"]}
    for chave in ("instagram_user_id", "instagram_actor_id"):
        if base.get(chave):
            spec[chave] = base[chave]
    if video_id:
        if link and "link" not in valor and cta.get("type") not in (None, "WHATSAPP_MESSAGE"):
            valor["link"] = link
        if valor:
            cta["value"] = valor
        dados = {"video_id": video_id, "image_url": miniatura, "message": mensagem,
                 "title": titulo, "link_description": descricao,
                 "call_to_action": cta or None,
                 "page_welcome_message": origem.get("page_welcome_message")}  # fmt: skip
        spec["video_data"] = {k: v for k, v in dados.items() if v}
        return spec
    if not link:
        raise SpecInvalida("o anúncio de referência não tem link de destino")
    dados = {"link": link, "message": mensagem, "name": titulo, "description": descricao,
             "caption": origem.get("caption"), "call_to_action": cta or None,
             "page_welcome_message": origem.get("page_welcome_message"),
             "image_hash": image_hash}  # fmt: skip
    spec["link_data"] = {k: v for k, v in dados.items() if v}
    return spec


def destino_legivel(spec: dict[str, Any]) -> str:
    if spec.get("publicacao"):
        return "o próprio post no Instagram, sem botão (como post impulsionado)"
    dados = spec.get("link_data") or spec.get("video_data") or {}
    tipo = (dados.get("call_to_action") or {}).get("type", "")
    link = dados.get("link") or ((dados.get("call_to_action") or {}).get("value") or {}).get("link")
    if "WHATSAPP" in tipo or "wa.me" in (link or "") or "whatsapp" in (link or ""):
        return "WhatsApp"
    if "MESSAGE" in tipo:
        return "Messenger ou Direct"
    if "LEAD" in tipo:
        return "formulário"
    return "site"


def insights(c: Candidato, evento: str | None) -> str:
    """O que o gestor precisa saber sobre o conjunto antes de confirmar."""
    partes = []
    n = len(c.anuncios_ativos)
    orc = f" e {reais(c.orcamento)} por dia" if c.orcamento else ""
    if n >= ANUNCIOS_DEMAIS:
        partes.append(f"Esse conjunto já tem {n} anúncios ativos{orc}. Com mais um, a verba "
                      "se divide ainda mais.")  # fmt: skip
        pior = c.pior_anuncio()
        if pior:
            o, t = pior
            como = (f"a {reais(t.gasto / t.conversoes)} por {rotulo(evento)}" if t.conversoes
                    else f"sem nenhum{'a' if rotulo(evento) in ('conversa', 'compra') else ''} "
                         f"{rotulo(evento)}")  # fmt: skip
            partes.append(f'Quando ativar o novo, vale pausar o "{o.nome}", que gastou '
                          f"{reais(t.gasto)} {como} nos últimos {DIAS_ANALISE} dias.")  # fmt: skip
    elif c.orcamento and c.cpa:
        por_dia = c.orcamento / c.cpa
        partes.append(f"Com {reais(c.orcamento)} por dia e o custo atual, o conjunto dá "
                      f"cerca de {por_dia:.0f} {rotulo(evento, plural=True)} por dia; o anúncio novo "
                      f"entra disputando essa verba com os outros {n}.")  # fmt: skip
    partes.append("Anúncio novo é uma edição relevante para a Meta: o conjunto pode voltar "
                  "ao aprendizado por alguns dias, então evite mexer nele junto.")  # fmt: skip
    return " ".join(partes)
