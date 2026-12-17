"""Grava respostas reais da Meta, anonimizadas, para os testes (critério da etapa 2).

Uso: uv run python scripts/gravar_respostas_meta.py --telefone 55... --conta <id>
         [--dias 7] [--saida tests/integracoes/respostas/meta_conta.json]

Faz só leituras e guarda até 10 itens por resposta (estrutura, métricas de poucos dias, pixels e alterações) e salva cada
resposta com:
- nomes de campanhas, anúncios, pessoas e públicos trocados por nomes fictícios;
- textos dos anúncios trocados por texto de exemplo e links por exemplo.com;
- todos os ids numéricos trocados por ids fictícios (de forma consistente);
- `extra_data` das alterações anonimizado do mesmo jeito (valores antes/depois viram
  rótulos fictícios, porque trazem nomes e textos reais);
- mensagens de boas-vindas e outros textos livres do cliente removidos;
- sem token, sem appsecret_proof e sem paginação (cada resposta vira página única).

Números (gasto, cliques, ações) e nomes de apps (ex.: Power Editor) são mantidos: são o
que os testes precisam e não identificam o cliente. Revise o arquivo antes de commitar.
"""

import argparse
import asyncio
import hashlib
import json
import re
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from requests.adapters import HTTPAdapter

from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.repositorios import usuario_por_telefone
from agente_trafego.db.session import get_sessionmaker
from agente_trafego.integracoes.meta.cliente import MetaAPI
from agente_trafego.integracoes.meta.conexao import token_meta
from agente_trafego.seguranca.cripto import get_cifrador

NOMES = {"name", "ad_name", "adset_name", "campaign_name", "actor_name", "object_name",
         "old_value", "new_value", "region", "city", "primary_city", "address_string"}  # fmt: skip
TEXTOS = {"body", "title", "message", "description", "link_description", "text", "caption",
          "children"}  # fmt: skip
LINKS = {"link", "link_url", "url", "image_url", "thumbnail_url", "picture", "website_url",
         "display_link", "canvas_uri"}  # fmt: skip
SEGREDOS = {"access_token", "appsecret_proof"}
# Texto livre do cliente (ex.: boas-vindas com a marca) e endereços (coordenadas, CEPs):
# saem inteiros.
REMOVER = {"page_welcome_message", "url_tags", "display_url", "instagram_permalink_url",
           "latitude", "longitude", "zips", "custom_locations", "places"}  # fmt: skip
ITENS_POR_RESPOSTA = 10  # o suficiente para os testes, sem um arquivo de megabytes
NUMERO_ID = re.compile(r"(?<![\d.])\d{6,}(?![\d.])")
VERSAO = re.compile(r"^/v\d+\.\d+/")


class Anonimizador:
    def __init__(self):
        self.ids: dict[str, str] = {}
        self.nomes: dict[str, str] = {}

    def id(self, real: str) -> str:
        if real not in self.ids:
            self.ids[real] = "9" + str(int(hashlib.sha256(real.encode()).hexdigest(), 16))[:14]
        return self.ids[real]

    def ids_no_texto(self, texto: str) -> str:
        return NUMERO_ID.sub(lambda m: self.id(m.group()), texto)

    def nome(self, chave: str, real: str) -> str:
        if real not in self.nomes:
            self.nomes[real] = f"{chave.replace('_name', '')} {len(self.nomes) + 1}"
        return self.nomes[real]

    def valor(self, chave: str | None, v):
        if isinstance(v, dict):
            return {k: self.valor(k, x) for k, x in v.items() if k not in REMOVER and k != "paging"}
        if isinstance(v, list):
            return [self.valor(chave, x) for x in v]
        e_id = chave is not None and (chave == "id" or chave.endswith(("_id", "_ids")))
        # Ids da Meta têm 15+ dígitos; métricas e orçamentos nunca chegam a 10.
        if (
            isinstance(v, int)
            and not isinstance(v, bool)
            and (len(str(v)) >= 10 or (e_id and len(str(v)) >= 6))
        ):
            return int(self.id(str(v)))
        if not isinstance(v, str):
            return v
        if chave == "extra_data":
            try:
                return json.dumps(self.valor(None, json.loads(v)))
            except ValueError:
                return "{}"
        if chave in NOMES:
            return self.nome(chave, v)
        if chave in TEXTOS:
            return f"Texto de exemplo {len(v) % 7}"
        if chave in LINKS:
            return "https://exemplo.com/pagina"
        return self.ids_no_texto(v)


class Gravador(HTTPAdapter):
    def __init__(self):
        super().__init__()
        self.respostas: list[dict] = []

    def send(self, request, **kwargs):
        resposta = super().send(request, **kwargs)
        url = urlparse(request.url)
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        if request.body:
            corpo = request.body if isinstance(request.body, str) else request.body.decode()
            params |= {k: v[0] for k, v in parse_qs(corpo).items()}
        for s in SEGREDOS:
            params.pop(s, None)
        self.respostas.append(
            {
                "metodo": request.method,
                "caminho": VERSAO.sub("", url.path),
                "params": params,
                "status": resposta.status_code,
                "corpo": resposta.json(),
            }
        )
        return resposta


def _cortar(corpo):
    if isinstance(corpo, dict) and isinstance(corpo.get("data"), list):
        return {**corpo, "data": corpo["data"][:ITENS_POR_RESPOSTA]}
    return corpo


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--telefone", required=True)
    p.add_argument("--conta", required=True)
    p.add_argument("--dias", type=int, default=7)
    p.add_argument("--saida", default="tests/integracoes/respostas/meta_conta.json")
    a = p.parse_args()

    async with get_sessionmaker()() as s:
        usuario, org = await usuario_por_telefone(s, a.telefone)
        externo = a.conta.removeprefix("act_")
        contas = [c for c in await contas_visiveis(s, usuario) if c.conta_externa_id == externo]
        if not contas:
            print("Conta não encontrada.")
            return 1
        token = await token_meta(s, organizacao_id=org.id, cifrador=get_cifrador())

    api = MetaAPI(token)
    gravador = Gravador()
    api.session.requests.mount("https://", gravador)
    fim = date.today() - timedelta(days=1)
    inicio = fim - timedelta(days=a.dias - 1)
    await api.estrutura(externo)
    await api.metricas_diarias(externo, inicio, fim)
    await api.sinais_rastreamento(externo, inicio, fim)
    await api.historico_alteracoes(
        externo, datetime.combine(inicio, datetime.min.time(), UTC), datetime.now(UTC)
    )

    anon = Anonimizador()
    saida = [
        {
            "metodo": r["metodo"],
            "caminho": anon.ids_no_texto(r["caminho"]),
            "params": {k: anon.ids_no_texto(v) for k, v in r["params"].items()},
            "status": r["status"],
            "corpo": anon.valor(None, _cortar(r["corpo"])),
        }
        for r in gravador.respostas
    ]
    conteudo = {
        "conta": anon.id(externo),
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat(),
        "respostas": saida,
    }
    texto = json.dumps(conteudo, ensure_ascii=False, indent=1)
    # Conferência final: nenhum id real pode sobrar como número inteiro no arquivo.
    numeros = set(re.findall(r"\d{6,}", texto))
    vazou = [real for real in anon.ids if real in numeros]
    if vazou:
        for real in vazou:  # mostra onde sobrou, sem mostrar o valor
            i = re.search(rf"(?<!\d){real}(?!\d)", texto).start()
            print("  ..." + texto[max(0, i - 80) : i].replace("\n", " ") + "<ID REAL>")
        print(f"Abortado: {len(vazou)} id(s) real(is) ainda aparecem no arquivo.")
        return 1
    Path(a.saida).parent.mkdir(parents=True, exist_ok=True)
    Path(a.saida).write_text(texto + "\n")
    print(f"{len(saida)} resposta(s) gravadas em {a.saida}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
