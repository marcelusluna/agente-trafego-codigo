"""Acesso à Marketing API da Meta com o SDK facebook-business.

Cada organização ganha a própria instância de FacebookAdsApi (nunca a global
`FacebookAdsApi.init`), para que o token de uma organização jamais seja usado
numa chamada de outra.
"""

import asyncio
import base64
import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import structlog
from facebook_business.adobjects.user import User
from facebook_business.api import FacebookAdsApi, FacebookResponse, FacebookSession
from facebook_business.exceptions import FacebookRequestError
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential

from agente_trafego.config import Settings, get_settings
from agente_trafego.integracoes.base import (
    AlteracaoConta,
    EstruturaConta,
    MetricaDiaria,
    ObjetoRef,
    SinalRastreamento,
    StatusObjeto,
    TipoObjeto,
)
from agente_trafego.integracoes.meta import automacoes
from agente_trafego.integracoes.meta import conversores as conv
from agente_trafego.integracoes.meta.limites import espera_necessaria, ler_uso
from agente_trafego.saude import converter_saude

log = structlog.get_logger(__name__)

CAMPOS_CONTA = [
    "id",
    "account_id",
    "name",
    "account_status",
    "currency",
    "timezone_name",
    "business",
]

# https://developers.facebook.com/docs/marketing-api/reference/ad-account (account_status)
STATUS_CONTA = {
    1: "ativa",
    2: "desativada",
    3: "pagamento pendente",
    7: "em análise de risco",
    8: "acerto pendente",
    9: "período de carência",
    100: "encerramento pendente",
    101: "encerrada",
    201: "ativa",
    202: "encerrada",
}

# Situação normalizada, a mesma de `StatusConta` no banco. Só "ativa" permite ações
# (ARQUITETURA.md, seção 8.6, item 6). Código desconhecido conta como desativada.
SITUACAO_CONTA = {
    1: "ativa",
    201: "ativa",
    3: "pagamento_pendente",
    8: "pagamento_pendente",
    9: "pagamento_pendente",
    7: "em_analise",
    2: "desativada",
    100: "encerrada",
    101: "encerrada",
    202: "encerrada",
}

# Permissões que a plataforma usa: leitura e, a partir da etapa 4, escrita.
ESCOPOS_NECESSARIOS = {"ads_read", "ads_management"}

CODIGO_TOKEN_INVALIDO = 190


POSTS_PAGINAS = 6  # até 300 posts recentes do perfil


class ErroMeta(Exception):
    def __init__(
        self,
        mensagem: str,
        codigo: int | None = None,
        subcodigo: int | None = None,
        transitorio: bool = False,
    ):
        super().__init__(mensagem)
        self.codigo = codigo
        self.subcodigo = subcodigo
        self.transitorio = transitorio

    @property
    def token_invalido(self) -> bool:
        return self.codigo == CODIGO_TOKEN_INVALIDO


@dataclass(frozen=True)
class ContaMeta:
    """Conta de anúncio como a Meta devolve, antes de virar `contas_anuncio` no banco."""

    id: str  # act_123...
    account_id: str  # 123...
    nome: str
    status: str  # texto para pessoas (ex.: "pagamento pendente")
    moeda: str
    fuso: str
    business_id: str | None
    business_nome: str | None
    situacao: str = "desativada"  # valor de StatusConta (ver SITUACAO_CONTA)

    @property
    def externo_id(self) -> str:
        """Id sem o prefixo `act_` (contrato `ContaPlataforma`)."""
        return self.account_id


@dataclass(frozen=True)
class InfoToken:
    usuario_id: str
    escopos: frozenset[str] | None  # None quando não foi possível consultar (sem App ID/Secret)
    expira_em: datetime | None  # None = não expira (típico de token de Usuário do Sistema)

    @property
    def escopos_faltando(self) -> set[str]:
        return set() if self.escopos is None else ESCOPOS_NECESSARIOS - self.escopos


def _erro(e: FacebookRequestError) -> ErroMeta:
    """Mensagem técnica + a explicação para pessoas que a Meta manda (error_user_msg),
    que diz qual campo faltou; a técnica fica no começo para quem procura nomes nela."""
    detalhe = ((e.body() or {}).get("error") or {}).get("error_user_msg") if isinstance(
        e.body(), dict) else None  # fmt: skip
    mensagem = e.api_error_message() or str(e)
    return ErroMeta(
        f"{mensagem}: {detalhe}" if detalhe and detalhe not in mensagem else mensagem,
        codigo=e.api_error_code(),
        subcodigo=e.api_error_subcode(),
        transitorio=bool(e.api_transient_error()),
    )


# Códigos de limite de chamada e falhas temporárias da Meta: vale tentar de novo.
# https://developers.facebook.com/docs/marketing-api/error-reference
CODIGOS_TRANSITORIOS = {1, 2, 4, 17, 32, 341, 613, 80000, 80003, 80004, 80005, 80008, 80014}


def transitorio(e: BaseException) -> bool:
    return isinstance(e, ErroMeta) and (e.transitorio or e.codigo in CODIGOS_TRANSITORIOS)


# Campos lidos de cada objeto (seção 11.1, item 7).
CAMPOS_CAMPANHA = [
    "id", "name", "status", "effective_status", "objective", "daily_budget",
    "lifetime_budget", "bid_strategy", "buying_type", "special_ad_categories",
    "start_time", "stop_time",
]  # fmt: skip
CAMPOS_CONJUNTO = [
    "id", "name", "campaign_id", "status", "effective_status", "daily_budget",
    "lifetime_budget", "optimization_goal", "billing_event", "bid_strategy", "bid_amount",
    "attribution_spec", "promoted_object", "destination_type", "targeting",
    "learning_stage_info", "issues_info", "start_time", "end_time",
]  # fmt: skip
CAMPOS_CRIATIVO = (
    # Miniatura em 600x600 (o padrão da Meta é 64x64, pequeno demais para avaliar o criativo).
    "creative.thumbnail_width(600).thumbnail_height(600)"
    "{id,object_type,title,body,call_to_action_type,link_url,image_url,image_hash,"
    "thumbnail_url,video_id,object_story_spec,asset_feed_spec}"
)
CAMPOS_ANUNCIO = [
    "id", "name", "adset_id", "campaign_id", "status", "effective_status",
    "ad_review_feedback", "issues_info", CAMPOS_CRIATIVO,
]  # fmt: skip
CAMPOS_INSIGHTS = [
    "ad_id", "ad_name", "adset_id", "adset_name", "campaign_id", "campaign_name",
    "date_start", "spend", "impressions", "reach", "clicks", "inline_link_clicks",
    "actions", "action_values", "results", *conv.CAMPOS_VIDEO,
]  # fmt: skip
CAMPOS_RELEVANCIA = [
    "ad_id", "date_start", "date_stop", "impressions", "quality_ranking",
    "engagement_rate_ranking", "conversion_rate_ranking",
]  # fmt: skip
CAMPOS_QUEBRA = ["campaign_id", "date_start", "date_stop", "spend", "impressions",
                 "inline_link_clicks", "results"]  # fmt: skip
CAMPOS_ATIVIDADE = [
    "event_time", "event_type", "translated_event_type", "actor_id", "actor_name",
    "application_id", "application_name", "object_id", "object_name", "object_type",
    "extra_data",
]  # fmt: skip
CAMPOS_POR_TIPO = {
    TipoObjeto.CAMPANHA: CAMPOS_CAMPANHA,
    TipoObjeto.CONJUNTO: CAMPOS_CONJUNTO,
    TipoObjeto.ANUNCIO: CAMPOS_ANUNCIO,
}
STATUS_ESCRITA = {StatusObjeto.ATIVO: "ACTIVE", StatusObjeto.PAUSADO: "PAUSED"}

# Acima disto, as métricas vêm por relatório assíncrono (não estoura limite nem tempo).
DIAS_RELATORIO_ASSINCRONO = 14


def converter_conta(dados: dict) -> ContaMeta:
    business = dados.get("business") or {}
    return ContaMeta(
        id=dados["id"],
        account_id=dados.get("account_id") or dados["id"].removeprefix("act_"),
        nome=dados.get("name") or "(sem nome)",
        status=STATUS_CONTA.get(
            dados.get("account_status"), f"status {dados.get('account_status')}"
        ),
        moeda=dados.get("currency", ""),
        fuso=dados.get("timezone_name", ""),
        business_id=business.get("id"),
        business_nome=business.get("name"),
        situacao=SITUACAO_CONTA.get(dados.get("account_status"), "desativada"),
    )


CAMPOS_SAUDE = (
    "currency,account_status,disable_reason,amount_spent,spend_cap,"
    "is_prepay_account,funding_source_details"
)


class MetaAPI:
    """Implementação Meta de `PlataformaAnuncios` (integracoes/base.py).

    O SDK é síncrono (requests); cada operação pública roda numa thread. Toda chamada
    passa por `_chamar`, que desacelera pelos cabeçalhos de uso e tenta de novo em erros
    temporários. `dormir` é injetável para os testes não esperarem de verdade.
    """

    def __init__(
        self,
        token: str,
        settings: Settings | None = None,
        dormir: Callable[[float], None] = time.sleep,
        tentativas: int = 7,
    ):
        self.dormir = dormir
        self.tentativas = tentativas
        self._espera = 0.0  # pausa antes da próxima chamada, pelo uso informado
        self._espera_erro = 0.0  # tempo de recuperação informado num erro de limite
        self.settings = s = settings or get_settings()
        app_secret = s.meta_app_secret.get_secret_value() or None
        # Com app_secret, o SDK assina cada chamada com appsecret_proof.
        self.session = FacebookSession(
            app_id=s.meta_app_id or None, app_secret=app_secret, access_token=token, timeout=30
        )
        self.api = FacebookAdsApi(self.session, api_version=s.meta_graph_version)
        self._token = token

    # --- operações síncronas (o SDK usa requests) ---

    def _listar_contas(self) -> list[ContaMeta]:
        try:
            cursor = User(fbid="me", api=self.api).get_ad_accounts(
                fields=CAMPOS_CONTA, params={"limit": 100}
            )
            return [converter_conta(dict(c)) for c in cursor]  # o cursor pagina sozinho
        except FacebookRequestError as e:
            raise _erro(e) from None

    def _inspecionar_token(self) -> InfoToken:
        s = self.settings
        app_secret = s.meta_app_secret.get_secret_value()
        try:
            if not (s.meta_app_id and app_secret):
                me = self.api.call("GET", ("me",), params={"fields": "id"}).json()
                return InfoToken(usuario_id=me["id"], escopos=None, expira_em=None)
            # debug_token usa o token do app; sessão separada, sem appsecret_proof da organização.
            sessao_app = FacebookSession(access_token=f"{s.meta_app_id}|{app_secret}", timeout=30)
            api_app = FacebookAdsApi(sessao_app, api_version=s.meta_graph_version)
            dados = api_app.call(
                "GET", ("debug_token",), params={"input_token": self._token}
            ).json()["data"]
        except FacebookRequestError as e:
            raise _erro(e) from None
        if not dados.get("is_valid"):
            erro = dados.get("error") or {}
            raise ErroMeta(
                erro.get("message", "token inválido"),
                codigo=erro.get("code", CODIGO_TOKEN_INVALIDO),
                subcodigo=erro.get("subcode"),
            )
        expira = dados.get("expires_at") or 0
        return InfoToken(
            usuario_id=str(dados.get("user_id", "")),
            escopos=frozenset(dados.get("scopes") or []),
            expira_em=datetime.fromtimestamp(expira, UTC) if expira else None,
        )

    # --- chamadas com limites e novas tentativas ---

    def _chamar_uma_vez(self, metodo: str, caminho, params: dict | None) -> FacebookResponse:
        if self._espera:
            log.info("meta.desacelerando", espera_s=round(self._espera, 1))
            self.dormir(self._espera)
        try:
            resposta = self.api.call(metodo, caminho, params=params)
        except FacebookRequestError as e:
            self._espera = 0.0
            self._espera_erro = espera_necessaria(ler_uso(e.http_headers() or {}))
            raise _erro(e) from None
        self._espera = espera_necessaria(ler_uso(resposta.headers()))
        return resposta

    def _chamar(self, metodo: str, caminho, params: dict | None = None) -> dict:
        for tentativa in Retrying(
            retry=retry_if_exception(transitorio),
            wait=self._esperar_nova_tentativa,
            stop=stop_after_attempt(self.tentativas),
            sleep=self.dormir,
            reraise=True,
        ):
            with tentativa:
                return self._chamar_uma_vez(metodo, caminho, params).json()
        raise AssertionError("inalcançável")

    def _esperar_nova_tentativa(self, estado) -> float:
        """Espera crescente (5 s, 10 s, 20 s... até 5 min), ou o tempo de recuperação
        que a Meta informou, o que for maior. O limite de usuário (código 17) costuma
        levar alguns minutos para liberar."""
        exponencial = wait_exponential(multiplier=5, min=5, max=300)(estado)
        espera, self._espera_erro = max(exponencial, self._espera_erro), 0.0
        log.warning("meta.nova_tentativa", tentativa=estado.attempt_number, espera_s=espera)
        return espera

    def _paginar(self, caminho, params: dict) -> Iterator[dict]:
        resposta = self._chamar("GET", caminho, params)
        while True:
            yield from resposta.get("data") or []
            proxima = (resposta.get("paging") or {}).get("next")
            if not proxima:
                return
            resposta = self._chamar("GET", proxima)  # a URL já traz os parâmetros

    # --- leituras (seção 11.1, item 7) ---

    def _moeda(self, conta: str) -> str:
        return self._chamar("GET", (conta,), {"fields": "currency"})["currency"]

    def _estrutura(self, conta_id: str) -> EstruturaConta:
        conta = _act(conta_id)
        moeda = self._moeda(conta)
        campanhas = self._paginar((conta, "campaigns"), _listagem(CAMPOS_CAMPANHA))
        conjuntos = self._paginar((conta, "adsets"), _listagem(CAMPOS_CONJUNTO))
        anuncios = list(self._paginar((conta, "ads"), _listagem(CAMPOS_ANUNCIO, limite=100)))
        objetos = [conv.converter_campanha(c, moeda) for c in campanhas]
        objetos += [conv.converter_conjunto(c, moeda) for c in conjuntos]
        objetos += [conv.converter_anuncio(a) for a in anuncios]
        criativos = [c for a in anuncios if (c := conv.converter_criativo(a))]
        return EstruturaConta(objetos=objetos, criativos=criativos)

    def _metricas_diarias(self, conta_id: str, inicio: date, fim: date) -> list[MetricaDiaria]:
        conta = _act(conta_id)
        params = {
            "level": "ad",
            "time_increment": 1,
            "time_range": {"since": inicio.isoformat(), "until": fim.isoformat()},
            "fields": ",".join(CAMPOS_INSIGHTS),
            "limit": 500,
        }
        if (fim - inicio).days + 1 > DIAS_RELATORIO_ASSINCRONO:
            linhas = self._relatorio_assincrono(conta, params)
        else:
            linhas = self._paginar((conta, "insights"), params)
        # Com `results`, a Meta devolve uma linha por anúncio e dia mesmo sem entrega: essas
        # linhas não têm informação e só incham o banco.
        return [conv.converter_metrica(d) for d in linhas
                if float(d.get("spend") or 0) or int(d.get("impressions") or 0)]  # fmt: skip

    def _relatorio_assincrono(self, conta: str, params: dict) -> Iterator[dict]:
        """Relatório assíncrono de insights: cria, espera concluir e pagina o resultado."""
        relatorio = self._chamar("POST", (conta, "insights"), params)["report_run_id"]
        espera = 2.0
        while True:
            estado = self._chamar(
                "GET", (relatorio,), {"fields": "async_status,async_percent_completion"}
            )
            status = estado.get("async_status")
            if status == "Job Completed":
                break
            if status in ("Job Failed", "Job Skipped"):
                raise ErroMeta(f"relatório de métricas da Meta falhou ({status})")
            self.dormir(espera)
            espera = min(espera * 1.5, 30.0)
        return self._paginar((relatorio, "insights"), {"limit": 500})

    def _relevancia_anuncios(self, conta_id: str, inicio: date, fim: date):
        params = {
            "level": "ad",
            "time_range": {"since": inicio.isoformat(), "until": fim.isoformat()},
            "fields": ",".join(CAMPOS_RELEVANCIA),
            "limit": 500,
        }
        return [conv.converter_relevancia(d)
                for d in self._paginar((_act(conta_id), "insights"), params)]  # fmt: skip

    def _quebras(self, conta_id: str, inicio: date, fim: date):
        saida = []
        for dimensao, breakdowns in conv.QUEBRAS.items():
            params = {
                "level": "campaign",
                "breakdowns": breakdowns,
                "time_range": {"since": inicio.isoformat(), "until": fim.isoformat()},
                "fields": ",".join(CAMPOS_QUEBRA),
                "limit": 500,
            }
            try:
                linhas = self._paginar((_act(conta_id), "insights"), params)
                saida += [conv.converter_segmento(d, dimensao) for d in linhas]
            except ErroMeta as e:  # uma quebra recusada não derruba as outras
                log.warning("meta.quebra_recusada", dimensao=dimensao, erro=str(e))
        return saida

    def _sinais_rastreamento(
        self, conta_id: str, inicio: date, fim: date
    ) -> list[SinalRastreamento]:
        conta = _act(conta_id)
        sinais: list[SinalRastreamento] = []
        pixels = self._paginar((conta, "adspixels"), {"fields": "id,name", "limit": 50})
        janela = {
            "start_time": int(datetime.combine(inicio, datetime.min.time(), UTC).timestamp()),
            "end_time": int(
                datetime.combine(fim + timedelta(days=1), datetime.min.time(), UTC).timestamp()
            ),
        }
        for pixel in pixels:
            for quebra in ("event", "event_source"):
                try:
                    dados = (
                        self._chamar(
                            "GET", (pixel["id"], "stats"), {"aggregation": quebra, **janela}
                        ).get("data")
                        or []
                    )
                except ErroMeta as e:
                    # Sem permissão no pixel (comum em pixel de outra BM): segue sem ele.
                    log.warning("meta.pixel_sem_acesso", pixel=pixel["id"], erro=str(e))
                    break
                sinais += conv.converter_stats_pixel(pixel["id"], dados, quebra)
        return sinais

    def _historico_alteracoes(
        self, conta_id: str, inicio: datetime, fim: datetime
    ) -> list[AlteracaoConta]:
        params = {
            "fields": ",".join(CAMPOS_ATIVIDADE),
            "since": int(inicio.timestamp()),
            "until": int(fim.timestamp()),
            "limit": 200,
        }
        return [
            conv.converter_atividade(d)
            for d in self._paginar((_act(conta_id), "activities"), params)
        ]

    def _ler_objeto(self, ref: ObjetoRef) -> dict[str, Any]:
        return self._chamar(
            "GET", (ref.externo_id,), {"fields": ",".join(CAMPOS_POR_TIPO[ref.tipo])}
        )

    # --- escritas (usadas só pelo Grafo de Execução, a partir da etapa 10) ---

    def _alterar_orcamento(self, ref: ObjetoRef, novo_valor: Decimal) -> dict[str, Any]:
        """Altera o orçamento do mesmo tipo (diário ou vitalício) que o objeto já usa."""
        if ref.tipo == TipoObjeto.ANUNCIO:
            raise ErroMeta("anúncio não tem orçamento; altere o conjunto ou a campanha")
        if novo_valor <= 0:
            raise ErroMeta("orçamento precisa ser maior que zero")
        atual = self._chamar(
            "GET", (ref.externo_id,), {"fields": "daily_budget,lifetime_budget,account_id"}
        )
        moeda = self._moeda(_act(atual["account_id"]))
        campo = "daily_budget" if atual.get("daily_budget") not in (None, "0") else None
        if campo is None and atual.get("lifetime_budget") not in (None, "0"):
            campo = "lifetime_budget"
        if campo is None:
            raise ErroMeta("o objeto não tem orçamento próprio (o orçamento está no outro nível)")
        antes = conv.de_centavos(atual[campo], moeda)
        self._chamar("POST", (ref.externo_id,), {campo: conv.para_centavos(novo_valor, moeda)})
        return {"campo": campo, "antes": str(antes), "depois": str(novo_valor), "moeda": moeda}

    def _alterar_status(self, ref: ObjetoRef, status: StatusObjeto) -> dict[str, Any]:
        antes = self._chamar("GET", (ref.externo_id,), {"fields": "status"}).get("status")
        self._chamar("POST", (ref.externo_id,), {"status": STATUS_ESCRITA[status]})
        return {"antes": antes, "depois": STATUS_ESCRITA[status]}

    # --- criação de anúncios (fase B): uma tentativa só, sem repetir sozinho ---

    def _escrever(self, caminho, params: dict, files: dict | None = None) -> dict:
        """POST que cria algo na conta. Não tenta de novo: se a resposta se perder no
        caminho, repetir poderia criar duas vezes. Quem chama decide o que fazer."""
        if self._espera:
            self.dormir(self._espera)
        try:
            resposta = self.api.call("POST", caminho, params=params, files=files)
        except FacebookRequestError as e:
            raise _erro(e) from None
        self._espera = espera_necessaria(ler_uso(resposta.headers()))
        return resposta.json()

    def _criativo_do_anuncio(self, anuncio_id: str) -> dict[str, Any]:
        campos = (
            "id,name,creative{id,name,object_story_spec,asset_feed_spec,object_type,"
            "object_id,instagram_user_id,instagram_actor_id,source_instagram_media_id,"
            "effective_object_story_id,call_to_action_type}"
        )
        return self._chamar("GET", (anuncio_id,), {"fields": campos})

    def _subir_imagem(self, conta_id: str, dados: bytes) -> dict[str, Any]:
        r = self._escrever(
            (_act(conta_id), "adimages"), {"bytes": base64.b64encode(dados).decode()}
        )
        imagem = next(iter((r.get("images") or {}).values()), None)
        if not imagem or not imagem.get("hash"):
            raise ErroMeta("a Meta não devolveu o código da imagem")
        return {"hash": imagem["hash"], "url": imagem.get("url")}

    def _iniciar_video(self, conta_id: str, dados: bytes, mime: str, nome: str) -> str:
        """Envia o vídeo e devolve o id; a Meta ainda vai processar (ver `_estado_video`)."""
        r = self._escrever(
            (_act(conta_id), "advideos"), {"name": nome}, files={"source": (nome, dados, mime)}
        )
        if not r.get("id"):
            raise ErroMeta("a Meta não devolveu o código do vídeo")
        return r["id"]

    def _estado_video(self, video_id: str) -> dict[str, Any]:
        """{"pronto": bool, "erro": bool, "miniatura": url ou None}."""
        v = self._chamar("GET", (video_id,), {"fields": "status,picture"})
        situacao = (v.get("status") or {}).get("video_status")
        return {"pronto": situacao == "ready" and bool(v.get("picture")),
                "erro": situacao == "error", "miniatura": v.get("picture")}  # fmt: skip

    def _subir_video(
        self, conta_id: str, dados: bytes, mime: str, nome: str, espera_max: float = 180
    ) -> dict[str, Any]:
        video_id = self._iniciar_video(conta_id, dados, mime, nome)
        esperado = 0.0
        while True:  # a Meta processa o vídeo antes de ele poder virar anúncio
            v = self._estado_video(video_id)
            if v["pronto"]:
                return {"id": video_id, "miniatura": v["miniatura"]}
            if v["erro"]:
                raise ErroMeta("a Meta não conseguiu processar o vídeo")
            if esperado >= espera_max:
                raise ErroMeta("o vídeo ainda está processando na Meta", transitorio=True)
            self.dormir(5)
            esperado += 5

    def _criar_criativo(
        self, conta_id: str, nome: str, spec: dict[str, Any] | None,
        campos: dict[str, Any] | None = None, validar: bool = False,
    ) -> str:  # fmt: skip
        """Cria o criativo com todos os recursos automáticos da Meta desligados. Se a
        Meta recusar algum por nome (não elegível), tira esse e tenta de novo: numa recusa
        de validação nada foi criado, então repetir não duplica.

        `spec` vira o object_story_spec (mídia nova); `campos` vai direto no criativo
        (publicação existente do Instagram: object_id, source_instagram_media_id...)."""
        base: dict[str, Any] = {"name": nome}
        if validar:  # a Meta confere tudo e não cria nada
            base["execution_options"] = json.dumps(["validate_only"])
        if spec is not None:
            base["object_story_spec"] = json.dumps(spec)
        for k, v in (campos or {}).items():
            base[k] = json.dumps(v) if isinstance(v, dict | list) else v
        recusados: set[str] = set()
        for _ in range(3):
            extra = {k: json.dumps(v) for k, v in automacoes.parametros(recusados).items()}
            try:
                r = self._escrever((_act(conta_id), "adcreatives"), {**base, **extra})
                break
            except ErroMeta as e:
                novos = automacoes.citados_no_erro(str(e), recusados) if e.codigo == 100 else set()
                if not novos:
                    raise
                log.warning("meta.automacao_nao_elegivel", recursos=sorted(novos))
                recusados |= novos
        else:
            raise ErroMeta("a Meta recusou o criativo")
        if validar:
            return ""
        if not r.get("id"):
            raise ErroMeta("a Meta não devolveu o código do criativo")
        return r["id"]

    def _post_do_instagram(self, ig_id: str, shortcode: str) -> dict[str, Any] | None:
        """O post do perfil com esse código (o que vem depois de /reel/ ou /p/ no link),
        procurado entre os mais recentes. None se não achar."""
        params: dict[str, Any] = {
            "fields": "id,shortcode,permalink,media_type,boost_eligibility_info", "limit": 50}  # fmt: skip
        for _ in range(POSTS_PAGINAS):
            try:
                d = self._chamar("GET", (ig_id, "media"), params)
            except ErroMeta as e:  # campo de elegibilidade fora desta versão da API
                if "boost_eligibility_info" not in str(e) or "boost" not in params["fields"]:
                    raise
                params = {**params, "fields": "id,shortcode,permalink,media_type"}
                d = self._chamar("GET", (ig_id, "media"), params)
            for post in d.get("data") or []:
                if post.get("shortcode") == shortcode or f"/{shortcode}/" in (
                    post.get("permalink") or ""
                ):
                    info = post.get("boost_eligibility_info") or {}
                    elegivel = info.get("eligible_to_boost")
                    return {"id": post["id"], "tipo": post.get("media_type"),
                            "elegivel": elegivel if isinstance(elegivel, bool) else None,
                            "motivo": info.get("boost_ineligible_reason")}  # fmt: skip
            depois = ((d.get("paging") or {}).get("cursors") or {}).get("after")
            if not depois or not (d.get("paging") or {}).get("next"):
                return None
            params = {**params, "after": depois}
        return None

    def _criar_anuncio_pausado(
        self, conta_id: str, conjunto_id: str, criativo_id: str, nome: str
    ) -> str:
        r = self._escrever(
            (_act(conta_id), "ads"),
            {
                "name": nome,
                "adset_id": conjunto_id,
                "creative": json.dumps({"creative_id": criativo_id}),
                "status": "PAUSED",  # nunca nasce ativo: quem ativa é o gestor
            },
        )
        if not r.get("id"):
            raise ErroMeta("a Meta não devolveu o código do anúncio")
        return r["id"]

    def _ler_anuncio(self, anuncio_id: str) -> dict[str, Any]:
        return self._chamar(
            "GET", (anuncio_id,), {"fields": "id,name,status,effective_status,adset_id"}
        )

    def _saude_conta(self, conta_id: str) -> dict[str, Any]:
        d = self._chamar("GET", (f"act_{conta_id}",), {"fields": CAMPOS_SAUDE})
        return converter_saude(dict(d))

    def _seguidores(self, conta_id: str) -> dict[str, Any] | None:
        """Total de seguidores do perfil do Instagram que a conta usa nos anúncios.

        O perfil é o mais usado nos anúncios ativos. None se a conta não anuncia com
        perfil do Instagram ou se o login não tem acesso a ele.
        """
        params = {"fields": "creative{instagram_user_id,instagram_actor_id}",
                  "effective_status": '["ACTIVE"]', "limit": 50}  # fmt: skip
        contagem: dict[str, int] = {}
        for ad in self._chamar("GET", (f"act_{conta_id}", "ads"), params).get("data") or []:
            c = ad.get("creative") or {}
            ig = c.get("instagram_user_id") or c.get("instagram_actor_id")
            if ig:
                contagem[ig] = contagem.get(ig, 0) + 1
        if not contagem:
            return None
        ig = max(contagem, key=lambda k: contagem[k])
        d = self._chamar("GET", (ig,), {"fields": "followers_count,username"})
        if d.get("followers_count") is None:
            return None
        return {"perfil": ig, "usuario": d.get("username"), "total": int(d["followers_count"])}

    def _estado_objeto(self, ref: ObjetoRef) -> dict[str, Any]:
        """Status configurado e orçamento diário (em reais) de um objeto, lidos agora."""
        d = self._chamar("GET", (ref.externo_id,),
                         {"fields": "status,effective_status,daily_budget,account_id"})  # fmt: skip
        orcamento = None
        if d.get("daily_budget") not in (None, "", "0") and d.get("account_id"):
            orcamento = conv.de_centavos(d["daily_budget"], self._moeda(_act(d["account_id"])))
        return {"status": d.get("status"), "efetivo": d.get("effective_status"),
                "orcamento": str(orcamento) if orcamento is not None else None}  # fmt: skip

    def _automacoes_do_anuncio(self, anuncio_id: str) -> list[str]:
        """Recursos automáticos da Meta ligados no criativo de um anúncio."""
        d = self._chamar("GET", (anuncio_id,), {
            "fields": "creative{degrees_of_freedom_spec,contextual_multi_ads}"})  # fmt: skip
        return automacoes.ligadas(d.get("creative") or {})

    def _duplicar(self, ref: ObjetoRef) -> str:
        """Cópia pausada de um anúncio (no mesmo conjunto) ou de um conjunto (com os
        anúncios). Devolve o id da cópia."""
        params: dict[str, Any] = {"status_option": "PAUSED"}
        if ref.tipo == TipoObjeto.CONJUNTO:
            params["deep_copy"] = "true"
        elif ref.tipo != TipoObjeto.ANUNCIO:
            raise ErroMeta("só duplico anúncio ou conjunto")
        r = self._escrever((ref.externo_id, "copies"), params)
        copia = r.get("copied_ad_id") or r.get("copied_adset_id")
        if not copia:
            raise ErroMeta("a Meta não devolveu o código da cópia")
        return copia

    # --- interface assíncrona ---

    async def listar_contas(self) -> list[ContaMeta]:
        return await asyncio.to_thread(self._listar_contas)

    async def inspecionar_token(self) -> InfoToken:
        return await asyncio.to_thread(self._inspecionar_token)

    async def estrutura(self, conta_id: str) -> EstruturaConta:
        return await asyncio.to_thread(self._estrutura, conta_id)

    async def metricas_diarias(self, conta_id: str, inicio: date, fim: date) -> list[MetricaDiaria]:
        return await asyncio.to_thread(self._metricas_diarias, conta_id, inicio, fim)

    async def sinais_rastreamento(
        self, conta_id: str, inicio: date, fim: date
    ) -> list[SinalRastreamento]:
        return await asyncio.to_thread(self._sinais_rastreamento, conta_id, inicio, fim)

    async def historico_alteracoes(
        self, conta_id: str, inicio: datetime, fim: datetime
    ) -> list[AlteracaoConta]:
        return await asyncio.to_thread(self._historico_alteracoes, conta_id, inicio, fim)

    async def relevancia_anuncios(self, conta_id: str, inicio: date, fim: date):
        return await asyncio.to_thread(self._relevancia_anuncios, conta_id, inicio, fim)

    async def quebras(self, conta_id: str, inicio: date, fim: date):
        return await asyncio.to_thread(self._quebras, conta_id, inicio, fim)

    async def ler_objeto(self, ref: ObjetoRef) -> dict[str, Any]:
        return await asyncio.to_thread(self._ler_objeto, ref)

    async def alterar_orcamento(self, ref: ObjetoRef, novo_valor: Decimal) -> dict[str, Any]:
        return await asyncio.to_thread(self._alterar_orcamento, ref, novo_valor)

    async def alterar_status(self, ref: ObjetoRef, status: StatusObjeto) -> dict[str, Any]:
        return await asyncio.to_thread(self._alterar_status, ref, status)

    async def subir_criativo(self, conta_id: str, midia: Any, spec: Any) -> dict[str, Any]:
        raise NotImplementedError("use subir_imagem/subir_video e criar_criativo")

    async def criativo_do_anuncio(self, anuncio_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._criativo_do_anuncio, anuncio_id)

    async def subir_imagem(self, conta_id: str, dados: bytes) -> dict[str, Any]:
        return await asyncio.to_thread(self._subir_imagem, conta_id, dados)

    async def subir_video(self, conta_id: str, dados: bytes, mime: str, nome: str):
        return await asyncio.to_thread(self._subir_video, conta_id, dados, mime, nome)

    async def criar_criativo(
        self, conta_id: str, nome: str, spec: dict[str, Any] | None,
        campos: dict[str, Any] | None = None, validar: bool = False,
    ) -> str:  # fmt: skip
        return await asyncio.to_thread(self._criar_criativo, conta_id, nome, spec, campos, validar)

    async def nome_do_perfil(self, ig_id: str) -> str | None:
        try:
            d = await asyncio.to_thread(self._chamar, "GET", (ig_id,), {"fields": "username"})
        except ErroMeta:
            return None
        return d.get("username")

    async def post_do_instagram(self, ig_id: str, shortcode: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._post_do_instagram, ig_id, shortcode)

    async def criar_anuncio_pausado(
        self, conta_id: str, conjunto_id: str, criativo_id: str, nome: str
    ) -> str:
        return await asyncio.to_thread(
            self._criar_anuncio_pausado, conta_id, conjunto_id, criativo_id, nome
        )

    async def estado_objeto(self, ref: ObjetoRef) -> dict[str, Any]:
        return await asyncio.to_thread(self._estado_objeto, ref)

    async def iniciar_video(self, conta_id: str, dados: bytes, mime: str, nome: str) -> str:
        return await asyncio.to_thread(self._iniciar_video, conta_id, dados, mime, nome)

    async def estado_video(self, video_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._estado_video, video_id)

    async def saude_conta(self, conta_id: str) -> dict[str, Any]:
        """Saldo pré-pago, limite de gasto e motivo de desativação (saude.py)."""
        return await asyncio.to_thread(self._saude_conta, conta_id)

    async def seguidores(self, conta_id: str) -> dict[str, Any] | None:
        """Total de seguidores do perfil do Instagram da conta (relatório diário)."""
        return await asyncio.to_thread(self._seguidores, conta_id)

    async def automacoes_do_anuncio(self, anuncio_id: str) -> list[str]:
        return await asyncio.to_thread(self._automacoes_do_anuncio, anuncio_id)

    async def duplicar(self, ref: ObjetoRef) -> str:
        return await asyncio.to_thread(self._duplicar, ref)

    async def ler_anuncio(self, anuncio_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._ler_anuncio, anuncio_id)


def _act(conta_id: str) -> str:
    return conta_id if conta_id.startswith("act_") else f"act_{conta_id}"


def _listagem(campos: list[str], limite: int = 200) -> dict[str, Any]:
    # Inclui pausados e arquivados: o histórico de 90 dias pode citar objetos já parados.
    filtro = [{"field": "effective_status", "operator": "NOT_IN", "value": ["DELETED"]}]
    return {"fields": ",".join(campos), "limit": limite, "filtering": json.dumps(filtro)}


FabricaMeta = Callable[[str], MetaAPI]


def get_fabrica_meta() -> FabricaMeta:
    return MetaAPI
