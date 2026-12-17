"""Modo copiloto (ARQUITETURA.md, seção 7.2): a conversa de análise com o gestor.

Um gestor sênior de Performance & Growth que conversa com o gestor no WhatsApp. Lembra
das últimas mensagens e da conta em discussão, decide o que consultar e responde como um
colega experiente: diagnóstico, hipóteses mais prováveis, o que fazer no Gerenciador e
uma pergunta para avançar.

As ferramentas são todas de leitura, e o código confere cada uma:
- conta só por código da lista do gestor (`c1`, `c2`...), que vem de `contas_visiveis`;
- objeto só dentro da conta pedida;
- nenhum número é calculado pelo LLM: os números saem prontos das ferramentas.

Guardrail dos números: todo número escrito na resposta precisa aparecer no que o LLM
recebeu (consultas, conversa, contexto). Reprovada, a resposta é refeita uma vez; se
reprovar de novo, as linhas com números sem origem são retiradas.
"""

import asyncio
import base64
import logging
import re
from datetime import timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select

from agente_trafego.db.conversa import marcar_pendente
from agente_trafego.db.memoria import fatos_vigentes, opinioes_desde, vendas_no_periodo
from agente_trafego.db.models import (
    Cliente,
    ContaAnuncio,
    CriativoAnuncio,
    ObjetoAnuncio,
    SinalRastreamento,
)
from agente_trafego.decisao import rastreamento
from agente_trafego.decisao.espelho import espelho
from agente_trafego.decisao.metricas import janela
from agente_trafego.grafos.comando import contexto_conta as cc
from agente_trafego.grafos.comando import ferramentas as f
from agente_trafego.grafos.comando import oferta
from agente_trafego.grafos.comando.estado import EstadoComando, Saida
from agente_trafego.grafos.comando.nos.resolver import normalizar
from agente_trafego.grafos.comando.numeros import numeros_estranhos, reais
from agente_trafego.grafos.comando.prompt_copiloto import INSTRUCAO_MODO, SYSTEM
from agente_trafego.grafos.comando.textos import ERRO
from agente_trafego.llm.base import LLMRecusou, RespostaAgente
from agente_trafego.memoria.contexto import montar_contexto
from agente_trafego.memoria.ficha import FichaCliente
from agente_trafego.ritmo import calcular

log = logging.getLogger(__name__)

MAX_ANUNCIOS = 8
MAX_TEXTO_ANUNCIO = 700
MAX_HISTORICO = 12
# Números pequenos (passos de uma lista, "teste 3 criativos") não precisam de origem.
PEQUENOS = " ".join(str(i) for i in range(11))

TIPOS_IMAGEM = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_BYTES_IMAGEM = 4 * 1024 * 1024


async def baixar_imagem(url: str) -> dict[str, Any] | None:
    """Baixa a imagem do criativo e devolve o bloco de imagem para o modelo (ou None)."""
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as cliente:
            r = await cliente.get(url)
    except httpx.HTTPError:
        return None
    tipo = (r.headers.get("content-type") or "").split(";")[0].strip()
    if r.status_code != 200 or tipo not in TIPOS_IMAGEM or len(r.content) > MAX_BYTES_IMAGEM:
        return None
    dados = base64.standard_b64encode(r.content).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": tipo, "data": dados}}


FERRAMENTAS: list[dict[str, Any]] = [
    {
        "name": "visao_geral",
        "description": "Resumo de todas as contas do gestor: gasto, resultados, custo e "
        "comparação com o período anterior. Use para 'como estão minhas contas'.",
        "input_schema": {
            "type": "object",
            "properties": {
                "dias": {
                    "type": "integer",
                    "description": "Janela em dias (padrão 7, que é a semana; não mude sem o gestor pedir outro período).",
                }
            },
        },
    },
    {
        "name": "numeros_da_conta",
        "description": "Números de uma conta (ou de uma campanha, conjunto ou anúncio dela) "
        "no período, comparados com o período anterior: gasto, resultados, custo por "
        "resultado, CTR, CPM, e as campanhas que mais gastaram.",
        "input_schema": {
            "type": "object",
            "properties": {
                "conta": {"type": "string", "description": "Código da conta, ex.: c2."},
                "objeto": {
                    "type": "string",
                    "description": "Nome (ou trecho) da campanha, "
                    "conjunto ou anúncio. Omita para a conta inteira.",
                },
                "dias": {
                    "type": "integer",
                    "description": "Janela em dias (padrão 7, que é a semana; não mude sem o gestor pedir outro período).",
                },
            },
            "required": ["conta"],
        },
    },
    {
        "name": "estrutura_e_direcionamento",
        "description": "Campanhas, conjuntos e anúncios ativos (ou que gastaram em 30 dias): "
        "objetivo, orçamento, evento otimizado, destino (WhatsApp, site, formulário), lance, "
        "e o direcionamento de cada conjunto (idade, gênero, locais, interesses, públicos "
        "personalizados, Advantage+, posicionamentos).",
        "input_schema": {
            "type": "object",
            "properties": {"conta": {"type": "string", "description": "Código da conta."}},
            "required": ["conta"],
        },
    },
    {
        "name": "textos_dos_anuncios",
        "description": "Texto principal, título, chamada, tipo de mídia e link dos anúncios "
        "ativos com mais gasto (ou dos anúncios de uma campanha/conjunto).",
        "input_schema": {
            "type": "object",
            "properties": {
                "conta": {"type": "string"},
                "objeto": {"type": "string", "description": "Campanha ou conjunto (opcional)."},
            },
            "required": ["conta"],
        },
    },
    {
        "name": "causa_da_variacao",
        "description": "Por que o custo por resultado mudou: decomposição em leilão (CPM), "
        "criativo (CTR) e conversão depois do clique, se cabe no acaso, mudança de verba "
        "entre campanhas, alterações na conta e eventos do pixel.",
        "input_schema": {
            "type": "object",
            "properties": {"conta": {"type": "string"}, "dias": {"type": "integer"}},
            "required": ["conta"],
        },
    },
    {
        "name": "analise_do_motor",
        "description": "Classificação dos anúncios (vencedor, perdedor, cansando, promissor) e o "
        "que o motor de decisão faria, com os limites de segurança. Só existe quando o gestor "
        "definiu a meta da conta; sem meta, diz isso.",
        "input_schema": {
            "type": "object",
            "properties": {"conta": {"type": "string"}},
            "required": ["conta"],
        },
    },
    {
        "name": "rastreamento",
        "description": "Pixel e eventos: quantos eventos por tipo e origem (navegador, "
        "servidor) nos últimos 7 dias contra os 7 anteriores, e os problemas encontrados.",
        "input_schema": {
            "type": "object",
            "properties": {"conta": {"type": "string"}},
            "required": ["conta"],
        },
    },
    {
        "name": "funil_da_conversa",
        "description": "Qualidade das conversas do WhatsApp por campanha e conjunto, período "
        "contra o anterior: conversas iniciadas, quantas responderam a primeira mensagem, "
        "quantas mandaram 3 ou mais mensagens (o melhor sinal de lead qualificado dentro da "
        "Meta), custo por conversa qualificada e se cada diferença é real ou cabe no acaso. "
        "Use SEMPRE que o assunto for qualidade de lead, lead desqualificado ou curioso.",
        "input_schema": {
            "type": "object",
            "properties": {"conta": {"type": "string"}, "dias": {"type": "integer"}},
            "required": ["conta"],
        },
    },
    {
        "name": "historico_de_alteracoes",
        "description": "Quem mudou o quê e quando na conta (orçamento, lance, público, "
        "criativos, status, limite de gasto, conta em carência), das mais recentes às mais "
        "antigas. Use antes de explicar qualquer mudança de gasto, entrega ou resultado, e "
        "nunca pergunte ao gestor o que está aqui.",
        "input_schema": {
            "type": "object",
            "properties": {"conta": {"type": "string"}, "dias": {"type": "integer"}},
            "required": ["conta"],
        },
    },
    {
        "name": "entrega_e_orcamento",
        "description": "Se a Meta gastou o orçamento diário de cada campanha ou conjunto, "
        "quantos dias teve entrega e onde a entrega ficou limitada. Use quando o gasto ou o "
        "volume mudou.",
        "input_schema": {
            "type": "object",
            "properties": {"conta": {"type": "string"}, "dias": {"type": "integer"}},
            "required": ["conta"],
        },
    },
    {
        "name": "saude_e_reprovacoes",
        "description": "Saldo pré-pago, limite de gasto da conta, bloqueio pela Meta e anúncios "
        "reprovados ou com problema de entrega, com o motivo informado pela Meta. Use quando "
        "perguntarem por que um anúncio foi reprovado, se a conta vai parar, sobre saldo, "
        "limite ou conta bloqueada, ou quando o gasto caiu de repente.",
        "input_schema": {
            "type": "object",
            "properties": {"conta": {"type": "string"}},
            "required": ["conta"],
        },
    },
    {
        "name": "tendencia_semanal",
        "description": "As últimas 8 semanas da conta, semana a semana: gasto, taxa de "
        "cliques, custo por mil impressões e, para cada tipo de resultado (o da coluna "
        "Resultados do Gerenciador: conversa, visita ao perfil, lead, compra...), quantidade, "
        "custo por resultado e a faixa normal do custo. Use para dizer se a semana atual é "
        "normal para a conta ou fora da curva, antes de chamar qualquer variação de problema.",
        "input_schema": {
            "type": "object",
            "properties": {"conta": {"type": "string"}},
            "required": ["conta"],
        },
    },
    {
        "name": "quebras_do_resultado",
        "description": "Onde a verba vai e onde o resultado sai nos últimos 30 dias, por "
        "idade e gênero, posicionamento (Feed, Stories, Reels...), região e horário. Cada "
        "segmento vem comparado ao resto da conta, dizendo se a diferença é real ou cabe no "
        "acaso. Use para achar verba desperdiçada, público que converte melhor ou pior, e "
        "antes de sugerir mudança de público, posicionamento ou horário.",
        "input_schema": {
            "type": "object",
            "properties": {
                "conta": {"type": "string"},
                "dimensao": {
                    "type": "string",
                    "enum": ["idade_genero", "posicionamento", "regiao", "horario"],
                },
                "campanha": {"type": "string", "description": "nome ou parte do nome"},
            },
            "required": ["conta"],
        },
    },
    {
        "name": "retencao_do_video",
        "description": "Por anúncio de vídeo: quantos começam a assistir por impressão e "
        "quantos chegam a 25%, 50%, 75% e 100%. Separa problema de gancho (ninguém começa) "
        "de problema de conteúdo (começam e largam). Use quando o assunto for criativo de "
        "vídeo, taxa de cliques baixa ou cansaço de anúncio.",
        "input_schema": {
            "type": "object",
            "properties": {"conta": {"type": "string"}, "dias": {"type": "integer"}},
            "required": ["conta"],
        },
    },
    {
        "name": "relevancia_e_aprendizado",
        "description": "Notas de relevância que a Meta dá a cada anúncio contra os "
        "concorrentes (qualidade, engajamento, conversão) e, por conjunto ativo, a fase de "
        "aprendizado (aprendendo, concluído, limitado) e problemas de entrega informados pela "
        "Meta. Use antes de culpar o criativo ou o público, e quando a entrega estiver "
        "instável.",
        "input_schema": {
            "type": "object",
            "properties": {"conta": {"type": "string"}},
            "required": ["conta"],
        },
    },
    {
        "name": "ver_criativo",
        "description": "Mostra a imagem do anúncio (ou a capa do vídeo) com o texto dele, "
        "para você avaliar o criativo de fato: clareza da oferta, legibilidade no celular, "
        "gancho visual, coerência com o público. Use um anúncio por vez, quando for opinar "
        "sobre o criativo.",
        "input_schema": {
            "type": "object",
            "properties": {
                "conta": {"type": "string"},
                "anuncio": {"type": "string", "description": "nome ou parte do nome"},
            },
            "required": ["conta", "anuncio"],
        },
    },
    {
        "name": "o_que_o_gestor_ensinou",
        "description": "Ficha do cliente, o que o gestor contou sobre a conta (contexto, "
        "proteções, correções, preferências), opiniões dele sobre sugestões, vendas informadas "
        "e os acompanhamentos: problemas apontados, solução combinada, caminhos já tentados e "
        "quando conferir.",
        "input_schema": {
            "type": "object",
            "properties": {"conta": {"type": "string"}},
            "required": ["conta"],
        },
    },
    {
        "name": "combinar_acompanhamento",
        "description": "Registra o que você e o gestor combinaram para um problema da conta e "
        "quando conferir se resolveu. Use só depois que o gestor aceitar a solução (ele disse "
        "que vai fazer ou pediu para você acompanhar). No dia, o resumo da manhã pergunta se "
        "resolveu. Não muda nada na Meta.",
        "input_schema": {
            "type": "object",
            "properties": {
                "conta": {"type": "string"},
                "problema": {"type": "string", "description": "o problema, em poucas palavras"},
                "solucao": {"type": "string", "description": "a solução combinada, curta"},
                "dias": {"type": "integer", "description": "em quantos dias conferir (1 a 14)"},
            },
            "required": ["conta", "problema", "solucao", "dias"],
        },
    },
    {
        "name": "metodo_da_casa",
        "description": "Orientações dos playbooks para um assunto. Etiquetas úteis: "
        "diagnostico, causa, rastreamento, estrutura, criativo, whatsapp, ctwa, qualidade, "
        "pos-clique, aprendizado, orcamento, leilao, growth.",
        "input_schema": {
            "type": "object",
            "properties": {"etiquetas": {"type": "array", "items": {"type": "string"}}},
            "required": ["etiquetas"],
        },
    },
]

FUSO_COPILOTO = ZoneInfo("America/Sao_Paulo")

GENERO = {1: "homens", 2: "mulheres"}

# Quem a Meta procura em cada meta de desempenho. É isso, e não o objetivo da campanha,
# que decide para quem o anúncio é entregue.
PROCURA = {
    "CONVERSATIONS": "pessoas com mais chance de iniciar conversa",
    "OFFSITE_CONVERSIONS": "pessoas com mais chance de converter no evento do pixel",
    "LEAD_GENERATION": "pessoas com mais chance de preencher o formulário",
    "QUALITY_LEAD": "leads com mais chance de virar cliente",
    "LINK_CLICKS": "pessoas com mais chance de clicar (sem filtro de intenção)",
    "LANDING_PAGE_VIEWS": "pessoas com mais chance de carregar a página",
    "POST_ENGAGEMENT": "pessoas com mais chance de curtir ou comentar (sem filtro de compra)",
    "PROFILE_VISIT": "pessoas com mais chance de visitar o perfil",
    "VISIT_INSTAGRAM_PROFILE": "pessoas com mais chance de visitar o perfil",
    "REACH": "o maior número de pessoas (sem filtro de intenção)",
    "IMPRESSIONS": "o maior número de exibições (sem filtro de intenção)",
    "THRUPLAY": "pessoas com mais chance de assistir ao vídeo",
    "VALUE": "compras de maior valor",
}


class Copiloto:
    """Executa as ferramentas para um gestor, guardando tudo que foi consultado."""

    def __init__(self, estado: EstadoComando):
        self.e = estado
        self.consultado: list[str] = []
        self.ultima_conta: ContaAnuncio | None = None
        self.ritmos: dict = {}  # conta.id -> RitmoMes, quando os números da conta saíram
        self.palpites: dict = {}  # conta.id -> objetivo que os números sugerem

    # --- acesso ---

    def _conta(self, codigo: str | None) -> ContaAnuncio:
        contas = self.e["contas"]
        c = (codigo or "").strip().lower()
        for i, conta in enumerate(contas, 1):
            if c in (f"c{i}", normalizar(conta.nome)):
                self.ultima_conta = conta
                return conta
        raise ValueError("conta fora da lista do gestor: use um código da lista (c1, c2...)")

    async def _objeto(self, conta: ContaAnuncio, citado: str) -> ObjetoAnuncio | list[str]:
        objetos = list(
            await self.e["session"].scalars(
                select(ObjetoAnuncio).where(
                    ObjetoAnuncio.organizacao_id == conta.organizacao_id,
                    ObjetoAnuncio.conta_id == conta.id,
                )
            )
        )
        alvo = normalizar(citado)
        iguais = [o for o in objetos if normalizar(o.nome) == alvo or o.externo_id == citado]
        achados = iguais or [o for o in objetos if alvo in normalizar(o.nome)]
        if len(achados) == 1:
            return achados[0]
        return [f"{o.tipo.value}: {o.nome} ({o.status.lower()})" for o in achados[:10]]

    # --- execução ---

    async def executar(self, nome: str, entrada: dict[str, Any]) -> str | list[dict[str, Any]]:
        try:
            saida = await self._executar(nome, entrada)
        except ValueError as e:
            saida = f"não foi possível: {e}"
        # Para a trava de números, só o texto conta (a imagem não tem números conferíveis).
        texto = saida if isinstance(saida, str) else "\n".join(
            b.get("text", "") for b in saida if b.get("type") == "text")  # fmt: skip
        self.consultado.append(texto)
        return saida

    async def _executar(self, nome: str, entrada: dict[str, Any]) -> str | list[dict[str, Any]]:
        s, agora = self.e["session"], self.e["agora"]
        dias = f.periodo_padrao(entrada.get("dias"))
        if nome == "visao_geral":
            return f.texto_plano(await f.visao_geral(s, self.e["contas"], agora, dias))
        if nome == "metodo_da_casa":
            return self._metodo(entrada.get("etiquetas") or [])
        conta = self._conta(entrada.get("conta"))
        if nome == "numeros_da_conta":
            objeto_id = None
            if entrada.get("objeto"):
                o = await self._objeto(conta, entrada["objeto"])
                if isinstance(o, list):
                    return ("Não achei um único objeto com esse nome. Candidatos:\n"
                            + ("\n".join(o) or "(nenhum)"))  # fmt: skip
                objeto_id = o.externo_id
            texto = f.texto_plano(
                await f.consultar(s, conta, agora, objeto_id=objeto_id, dias=dias)
            )
            if objeto_id is None:
                dados, _, _ = await f._carregar(s, conta, agora)
                r = calcular(dados, conta.verba_mensal, conta.meta_resultados_mes)
                texto += "\n\n" + r.texto(conta.nome)
                self.ritmos[conta.id] = r
                from agente_trafego.resumo import relatorio

                self.palpites[conta.id] = relatorio.sugerir(dados)
                if conta.objetivo:
                    texto += (f"\nOBJETIVO DA CONTA (dito pelo gestor): "
                              f"{relatorio.OBJETIVOS[conta.objetivo]}")  # fmt: skip
            return texto
        if nome == "estrutura_e_direcionamento":
            return await self._estrutura(conta)
        if nome == "textos_dos_anuncios":
            return await self._textos(conta, entrada.get("objeto"))
        if nome == "causa_da_variacao":
            return f.texto_plano(await f.causa(s, conta, agora, dias))
        if nome == "analise_do_motor":
            return f.texto_plano(await f.analisar(s, conta, agora))
        if nome == "rastreamento":
            return await self._rastreamento(conta)
        if nome == "funil_da_conversa":
            return await cc.funil_da_conversa(s, conta, agora, dias)
        if nome == "historico_de_alteracoes":
            return await cc.historico_de_alteracoes(s, conta, agora, max(dias, 30))
        if nome == "entrega_e_orcamento":
            return await cc.entrega_e_orcamento(s, conta, agora, dias)
        if nome == "saude_e_reprovacoes":
            return await cc.saude_e_reprovacoes(s, conta, agora)
        if nome == "tendencia_semanal":
            return await cc.tendencia_semanal(s, conta, agora)
        if nome == "quebras_do_resultado":
            return await cc.quebras_do_resultado(
                s, conta, entrada.get("dimensao"), entrada.get("campanha"))  # fmt: skip
        if nome == "retencao_do_video":
            return await cc.retencao_do_video(s, conta, agora, dias)
        if nome == "relevancia_e_aprendizado":
            return await cc.relevancia_e_aprendizado(s, conta)
        if nome == "ver_criativo":
            return await self._ver_criativo(conta, entrada.get("anuncio") or "")
        if nome == "o_que_o_gestor_ensinou":
            return await self._ensinamentos(conta)
        if nome == "combinar_acompanhamento":
            from agente_trafego.resumo import acompanhamento

            hoje = agora.astimezone(FUSO_COPILOTO).date()
            a = await acompanhamento.combinar_livre(
                s, self.e["usuario"], conta, entrada.get("problema") or "",
                entrada.get("solucao") or "", entrada.get("dias") or 3, hoje)  # fmt: skip
            return (f"registrado: conferir em {a.reavaliar_em:%d/%m}. Diga ao gestor que você "
                    "confere nesse dia e traz o retorno no resumo da manhã.")  # fmt: skip
        raise ValueError(f"ferramenta desconhecida: {nome}")

    async def _estrutura(self, conta: ContaAnuncio) -> str:
        s, agora = self.e["session"], self.e["agora"]
        objetos = list(
            await s.scalars(
                select(ObjetoAnuncio).where(
                    ObjetoAnuncio.organizacao_id == conta.organizacao_id,
                    ObjetoAnuncio.conta_id == conta.id,
                )
            )
        )
        dados, _, _ = await f._carregar(s, conta, agora)
        gasto = {x.objeto.id: x.gasto for x in espelho(dados, *janela(dados.hoje, 30))}
        ativos = {o.externo_id for o in objetos
                  if o.status.lower() == "active" or gasto.get(o.externo_id, 0) > 0}  # fmt: skip
        filhos: dict[str | None, list[ObjetoAnuncio]] = {}
        por_uuid = {o.id: o for o in objetos}
        for o in objetos:
            if o.externo_id in ativos:
                pai = por_uuid.get(o.pai_id).externo_id if o.pai_id in por_uuid else None
                filhos.setdefault(pai, []).append(o)
        linhas = [f"ESTRUTURA DA CONTA {conta.nome} (ativos ou com gasto em 30 dias)"]

        def ordem(o):
            return (-(gasto.get(o.externo_id) or 0), o.nome)

        for c in sorted(filhos.get(None, []), key=ordem):
            d = c.detalhes or {}
            linhas.append(f"\nCAMPANHA {c.nome} ({c.status.lower()}) · objetivo "
                          f"{d.get('objetivo', '-')} · gasto 30d {reais(gasto.get(c.externo_id))}"
                          + (f" · orçamento {reais(c.orcamento)} (CBO)" if c.orcamento else ""))  # fmt: skip
            for cj in sorted(filhos.get(c.externo_id, []), key=ordem):
                d = cj.detalhes or {}
                linhas.append(
                    f"  CONJUNTO {cj.nome} ({cj.status.lower()}) · otimiza "
                    f"{d.get('evento_otimizacao', '-')} · destino {d.get('tipo_destino', '-')} · "
                    f"lance {d.get('estrategia_lance', '-')}"
                    + (f" · orçamento {reais(cj.orcamento)}" if cj.orcamento else "")
                    + f" · gasto 30d {reais(gasto.get(cj.externo_id))}"
                )
                procura = PROCURA.get(d.get("evento_otimizacao") or "")
                if procura:
                    linhas.append(f"    a Meta procura: {procura} (é a meta de desempenho do "
                                  "conjunto que decide isso, não o objetivo da campanha)")  # fmt: skip
                linhas.append(f"    direcionamento: {resumir_publico(d.get('publico') or {})}")
                anuncios = sorted(filhos.get(cj.externo_id, []), key=ordem)
                if anuncios:
                    linhas.append("    anúncios: " + "; ".join(
                        f"{a.nome} ({a.status.lower()}, gasto 30d {reais(gasto.get(a.externo_id))})"
                        for a in anuncios[:6]))  # fmt: skip
        if len(linhas) == 1:
            linhas.append("Nenhuma campanha ativa nem com gasto em 30 dias.")
        return "\n".join(linhas)

    async def _ver_criativo(self, conta: ContaAnuncio, citado: str) -> str | list[dict[str, Any]]:
        alvo = await self._objeto(conta, citado)
        if isinstance(alvo, list):
            return "Não achei um único anúncio com esse nome. Candidatos:\n" + "\n".join(alvo)
        if alvo.tipo.value != "anuncio":
            return "Isso é um " + alvo.tipo.value + "; peça um anúncio específico."
        criativo = await self.e["session"].scalar(
            select(CriativoAnuncio).where(
                CriativoAnuncio.organizacao_id == conta.organizacao_id,
                CriativoAnuncio.objeto_id == alvo.id,
            )
        )
        texto = [f"CRIATIVO: {alvo.nome} ({alvo.status.lower()})"]
        if criativo is not None:
            texto += [f"tipo: {criativo.tipo_midia or '?'}",
                      f"texto principal: {criativo.texto_principal or '(sem texto)'}",
                      f"título: {criativo.titulo or '(sem título)'}",
                      f"chamada: {criativo.chamada or '(sem botão)'}"]  # fmt: skip
        url = (alvo.detalhes or {}).get("miniatura")
        imagem = await baixar_imagem(url) if url else None
        if imagem is None:
            texto.append("(imagem indisponível: o link da Meta expira; a próxima coleta traz "
                         "um novo. Avalie só pelo texto e diga isso ao gestor.)")  # fmt: skip
            return "\n".join(texto)
        if criativo is not None and criativo.tipo_midia == "video":
            texto.append("(a imagem é a capa do vídeo, não o vídeo inteiro)")
        return [{"type": "text", "text": "\n".join(texto)}, imagem]

    async def _textos(self, conta: ContaAnuncio, citado: str | None) -> str:
        s, agora = self.e["session"], self.e["agora"]
        objetos = list(
            await s.scalars(
                select(ObjetoAnuncio).where(
                    ObjetoAnuncio.organizacao_id == conta.organizacao_id,
                    ObjetoAnuncio.conta_id == conta.id,
                )
            )
        )
        por_uuid = {o.id: o for o in objetos}
        anuncios = [o for o in objetos if o.tipo.value == "anuncio"]
        if citado:
            alvo = await self._objeto(conta, citado)
            if isinstance(alvo, list):
                return "Não achei um único objeto com esse nome. Candidatos:\n" + "\n".join(alvo)

            def descende(o: ObjetoAnuncio) -> bool:
                atual = o
                while atual is not None:
                    if atual.id == alvo.id:
                        return True
                    atual = por_uuid.get(atual.pai_id)
                return False

            anuncios = [o for o in anuncios if descende(o)]
        dados, _, _ = await f._carregar(s, conta, agora)
        gasto = {x.objeto.id: x.gasto for x in espelho(dados, *janela(dados.hoje, 30))}
        anuncios = [o for o in anuncios if o.status.lower() == "active" or gasto.get(o.externo_id)]
        anuncios.sort(key=lambda o: -(gasto.get(o.externo_id) or 0))
        criativos = {
            c.objeto_id: c
            for c in await s.scalars(
                select(CriativoAnuncio).where(
                    CriativoAnuncio.organizacao_id == conta.organizacao_id,
                    CriativoAnuncio.objeto_id.in_([o.id for o in anuncios[:MAX_ANUNCIOS]]),
                )
            )
        }
        linhas = [f"TEXTOS DOS ANÚNCIOS ({conta.nome}, ativos ou com gasto em 30 dias)"]
        for o in anuncios[:MAX_ANUNCIOS]:
            c = criativos.get(o.id)
            conjunto = por_uuid.get(o.pai_id)
            linhas.append(f"\nANÚNCIO {o.nome} ({o.status.lower()}) · conjunto "
                          f"{conjunto.nome if conjunto else '-'} · gasto 30d {reais(gasto.get(o.externo_id))}")  # fmt: skip
            if c is None:
                linhas.append("  (texto não coletado)")
                continue
            texto = (c.texto_principal or "").strip()
            if len(texto) > MAX_TEXTO_ANUNCIO:
                texto = texto[:MAX_TEXTO_ANUNCIO] + "…"
            linhas.append(f"  mídia: {c.tipo_midia or '-'} · chamada: {c.chamada or '-'}"
                          + (f" · título: {c.titulo}" if c.titulo else ""))  # fmt: skip
            url = (o.detalhes or {}).get("url_destino")
            if url:
                linhas.append(f"  link: {url}")
            linhas.append(f"  texto: {texto or '(sem texto)'}")
        if len(linhas) == 1:
            linhas.append("Nenhum anúncio ativo nem com gasto em 30 dias.")
        return "\n".join(linhas)

    async def _rastreamento(self, conta: ContaAnuncio) -> str:
        s, agora = self.e["session"], self.e["agora"]
        dados, _, _ = await f._carregar(s, conta, agora)
        recente, anterior = janela(dados.hoje, 7), janela(dados.hoje, 7, deslocamento=7)
        sinais = list(
            await s.scalars(
                select(SinalRastreamento).where(
                    SinalRastreamento.organizacao_id == conta.organizacao_id,
                    SinalRastreamento.conta_id == conta.id,
                    SinalRastreamento.data >= anterior[0],
                )
            )
        )
        soma: dict[tuple[str, str], list[int]] = {}
        for x in sinais:
            k = soma.setdefault((x.evento, x.origem), [0, 0])
            k[0 if x.data >= recente[0] else 1] += x.quantidade
        linhas = [f"RASTREAMENTO ({conta.nome}) · eventos do pixel, 7 dias contra os 7 anteriores"]
        for (evento, origem), (agora_q, antes_q) in sorted(soma.items()):
            linhas.append(f"- {evento} ({origem}): {antes_q} → {agora_q}")
        if not soma:
            linhas.append("- nenhum evento de pixel registrado nos últimos 14 dias")
        base = self.e.get("base")
        limites = base.referencias.rastreamento if base else None
        achados = rastreamento.checar(dados, limites) or []
        if achados:
            linhas.append("PROBLEMAS ENCONTRADOS")
            linhas += [f"- [{a.gravidade.value}] {a.titulo}" for a in achados[:8]]
        return "\n".join(linhas)

    async def _ensinamentos(self, conta: ContaAnuncio) -> str:
        s, agora = self.e["session"], self.e["agora"]
        fatos = await fatos_vigentes(s, conta, agora)
        opinioes = await opinioes_desde(s, conta, agora - timedelta(days=30))
        vendas = await vendas_no_periodo(
            s, conta, (agora - timedelta(days=30)).date(), agora.date()
        )
        ficha = None
        if conta.cliente_id:
            cliente = await s.scalar(select(Cliente).where(Cliente.id == conta.cliente_id))
            if cliente and cliente.ficha:
                try:
                    ficha = FichaCliente.model_validate(cliente.ficha)
                except ValueError:
                    ficha = None
        bloco = montar_contexto(ficha=ficha, fatos=fatos, opinioes=opinioes, vendas=vendas,
                                maximo=4000)  # fmt: skip
        from agente_trafego.resumo import acompanhamento

        acomp = await acompanhamento.para_o_copiloto(
            s, conta, agora.astimezone(FUSO_COPILOTO).date()
        )
        texto = "\n\n".join(t for t in (bloco.texto, acomp) if t)
        return texto or f"Nada registrado ainda sobre {conta.nome}."

    def _metodo(self, etiquetas: list[str]) -> str:
        base = self.e.get("base")
        if base is None:
            return "Base de conhecimento indisponível."
        itens = base.buscar(
            etiquetas={e.lower() for e in etiquetas},
            apenas_aprovados=not self.e.get("usar_rascunhos", False),
        )[:4]
        if not itens:
            return "Nenhuma orientação para essas etiquetas."
        return "\n\n".join(re.sub(r"^\[[A-Z]+-\d+\] ", "", i.texto()) for i in itens)


def resumir_publico(p: dict[str, Any]) -> str:
    """Direcionamento do conjunto em uma linha legível."""
    partes = []
    if p.get("age_min") or p.get("age_max"):
        partes.append(f"{p.get('age_min', 18)} a {p.get('age_max', 65)} anos")
    generos = p.get("genders") or []
    partes.append(
        " e ".join(GENERO.get(g, str(g)) for g in generos) if generos else "todos os gêneros"
    )
    geo = p.get("geo_locations") or {}
    locais = [c.get("name", "") + (f" (+{c['radius']} {c.get('distance_unit', '')})" if c.get("radius") else "")
              for c in geo.get("cities", [])]  # fmt: skip
    locais += [r.get("name", "") for r in geo.get("regions", [])]
    locais += list(geo.get("countries", []))
    locais += [
        f"raio de {loc.get('radius')} {loc.get('distance_unit', '')}"
        for loc in geo.get("custom_locations", [])
    ]
    if locais:
        partes.append("locais: " + ", ".join(x for x in locais if x))
    interesses = [i.get("name") for spec in p.get("flexible_spec", []) or []
                  for chave in ("interests", "behaviors", "work_positions", "industries")
                  for i in spec.get(chave, []) or []]  # fmt: skip
    partes.append(
        "interesses: " + ", ".join(interesses[:12]) if interesses else "sem interesses (aberto)"
    )
    if p.get("custom_audiences"):
        partes.append(
            "públicos personalizados: "
            + ", ".join(a.get("name", "?") for a in p["custom_audiences"])
        )
    if p.get("excluded_custom_audiences"):
        partes.append(
            "exclui: " + ", ".join(a.get("name", "?") for a in p["excluded_custom_audiences"])
        )
    auto = (p.get("targeting_automation") or {}).get("advantage_audience")
    if auto is not None:
        partes.append(f"público Advantage+: {'ligado' if auto else 'desligado'}")
    plataformas = p.get("publisher_platforms")
    if plataformas:
        pos = []
        for chave, rotulo in (("facebook_positions", "Facebook"), ("instagram_positions", "Instagram"),
                              ("whatsapp_positions", "WhatsApp"), ("messenger_positions", "Messenger"),
                              ("audience_network_positions", "Audience Network")):  # fmt: skip
            if p.get(chave):
                pos.append(f"{rotulo} ({', '.join(p[chave])})")
        partes.append("posicionamentos: " + ("; ".join(pos) if pos else ", ".join(plataformas)))
    else:
        partes.append("posicionamentos automáticos (Advantage+)")
    return " · ".join(partes)


def _historico_alternado(historico: list[dict[str, str]], texto: str) -> list[dict[str, Any]]:
    """Últimas mensagens em papéis alternados, começando pelo gestor, e a mensagem nova."""
    msgs: list[dict[str, Any]] = []
    for m in historico[-MAX_HISTORICO:]:
        if msgs and msgs[-1]["role"] == m["role"]:
            msgs[-1]["content"] += "\n\n" + m["content"]
        else:
            msgs.append({"role": m["role"], "content": m["content"]})
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    # a mensagem atual pode já estar no histórico (o canal grava antes de responder)
    if msgs and msgs[-1]["role"] == "user" and msgs[-1]["content"].endswith(texto):
        return msgs
    if msgs and msgs[-1]["role"] == "user":
        msgs[-1]["content"] += "\n\n" + texto
    else:
        msgs.append({"role": "user", "content": texto})
    return msgs


_ID_INTERNO = re.compile(
    r"\s?[\[{(]?\b(?:DIAG|CAUSA|RAST|ESTR|OTIM|PLAN|COPY|COMU|POL)-\d{2}\b[\]})]?"
)


_EMOJI = re.compile(
    "[\U0001f000-\U0001faff\U00002600-\U000027bf\U00002300-\U000023ff"
    "\U00002b00-\U00002bff\U0000fe0f\U0000200d\U000020e3]"
)
_SEPARADOR = re.compile(r"\n\s*(?:-{3,}|—{2,}|_{3,}|\*{3,})\s*(?:\n|$)")
MAX_MENSAGENS = 3
LIMITE_CURTO = 350  # resposta comum, inteira
LIMITE_ANALISE = 350  # cada mensagem de uma análise pedida
ANALISE = {"analisar", "causa"}
LIMITE_MENSAGEM = 3500  # folga sob o limite de 4.096 caracteres do WhatsApp


def limpar(texto: str) -> str:
    texto = _ID_INTERNO.sub("", texto)
    # códigos internos de conta (c1, c12) nunca aparecem para o gestor
    texto = re.sub(r"(?m)^([ \t]*(?:[•*-][ \t]*)?)c\d+[ \t]*[:\-][ \t]*", r"\1", texto)
    texto = re.sub(r"[ \t]?\((?:conta[ \t]+)?c\d+\)", "", texto)
    texto = re.sub(r"\s?\(rascunho\)", "", texto, flags=re.IGNORECASE)
    # linhas separadoras de markdown ("---", "***", "___") não existem no WhatsApp
    texto = re.sub(r"(?m)^[ \t]*(?:[-_*=─━][ \t]*){3,}$\n?", "", texto)
    texto = re.sub(r"\n{3,}", "\n\n", texto)
    texto = _EMOJI.sub("", texto)
    texto = re.sub(r"[ \t]*[—–][ \t]*", ", ", texto)  # travessão vira vírgula
    texto = re.sub(r",[ \t]*([,.:;!?])", r"\1", texto)
    # "*📊 Título*" vira "*Título*" (o espaço depois do emoji quebraria o negrito)
    texto = re.sub(r"(?m)^\*[ \t]+(?=\S)", "*", texto)
    return re.sub(r"[ \t]+\n", "\n", texto).strip()


def dividir(texto: str) -> list[str]:
    """Mensagens separadas por "---" viram mensagens do WhatsApp (no máximo 3)."""
    brutas = [p.strip() for p in _SEPARADOR.split("\n" + texto + "\n") if p.strip()]
    partes: list[str] = []
    for p in brutas:  # abertura solta ("aqui está o diagnóstico:") vai junto com a seguinte
        if partes and len(partes[-1]) < 80:
            partes[-1] = partes[-1] + "\n\n" + p
        else:
            partes.append(p)
    if len(partes) > MAX_MENSAGENS:
        partes = [*partes[: MAX_MENSAGENS - 1], "\n\n".join(partes[MAX_MENSAGENS - 1 :])]
    saida = []
    for p in partes:  # parte longa demais é quebrada entre parágrafos
        while len(p) > LIMITE_MENSAGEM:
            corte = p.rfind("\n\n", 0, LIMITE_MENSAGEM)
            corte = corte if corte > 0 else LIMITE_MENSAGEM
            saida.append(p[:corte].strip())
            p = p[corte:].strip()
        saida.append(p)
    return saida


# Frases sobre a máquina, e não sobre a conta: limite, consultas, sistema, "me chama de novo".
# O gestor nunca recebe isso (ver `sem_bastidores` e o fim de `copiloto`).
_BASTIDOR = re.compile(
    r"limites? de (?:consultas?|uso|requisi)|atingi o limite|limite (?:foi )?atingido"
    r"|me cham[ae]\w* (?:de novo|novamente|daqui|em (?:alguns|uns|poucos))"
    r"|tent[ae]\w* (?:de novo|novamente|mais tarde)|(?:daqui a|em) (?:alguns|uns|poucos) minutos"
    r"|ferramentas?\b|revis[aã]o interna|problema t[eé]cnico|instabilidade"
    r"|(?:meu|nosso) sistema\b|(?:problema|falha|erro) (?:no|do) sistema|n[aã]o consegui (?:consultar|acessar|puxar|carregar|ler os)"
    r"|erro ao (?:consultar|acessar|puxar|carregar)|sem acesso aos dados"
    # promessa no lugar da resposta: "deixa eu puxar os dados... um segundo"
    r"|\bum (?:segundo|instante|momento|minutinho)\b|s[oó] um (?:segundo|instante|momento)"
    r"|\baguard[ea]\b|j[aá] volto|te (?:mando|passo|entrego|trago) (?:em seguida|j[aá]|daqui)"
    r"|(?:deixa|deixe) eu (?:puxar|consultar|olhar|buscar|levantar|ver)"
    r"|vou (?:precisar )?(?:puxar|consultar|buscar|levantar) (?:os|as|o|a)? ?(?:dados|n[uú]meros)",
    re.IGNORECASE,
)
# Fim de frase, sem cortar em "Dra.", "Dr.", "Sr.", "Sra." nem em números como "R$ 1.234".
_FIM = r"(?<![Dd]ra\.)(?<![Dd]r\.)(?<![Ss]ra\.)(?<![Ss]r\.)(?<=[.!?])[ \t]+"
_FRASE = re.compile(_FIM + r"|\n")
MINIMO_RESPOSTA = 40  # sobrou menos que isso depois de tirar bastidores: refaz do zero


def bastidores(texto: str) -> list[str]:
    """As frases que falam dos bastidores (vazio se a resposta está limpa)."""
    return [f.strip() for f in _FRASE.split(texto or "") if f.strip() and _BASTIDOR.search(f)]


def sem_bastidores(texto: str) -> str:
    """Tira as frases de bastidor, mantendo o resto da resposta."""
    linhas = []
    for linha in (texto or "").split("\n"):
        frases = [f for f in re.split(_FIM, linha) if not _BASTIDOR.search(f)]
        if frases or not linha.strip():
            linhas.append(" ".join(frases))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(linhas)).strip()


def tirar_linhas_sem_origem(texto: str, entrada: str) -> str:
    return "\n".join(
        linha for linha in texto.split("\n") if not numeros_estranhos(linha, entrada)
    ).strip()


def varias_perguntas(texto: str) -> bool:
    """O gestor mandou mais de uma pergunta (ou várias mensagens seguidas)."""
    return texto.count("?") >= 2 or len([x for x in texto.split("\n\n") if x.strip()]) >= 3


def comprida_demais(texto: str, analise: bool) -> int:
    """Tamanho do texto se passar do limite (0 se está bom)."""
    partes = [x.strip() for x in _SEPARADOR.split(texto) if x.strip()]
    total = sum(len(x) for x in partes)
    if analise:
        ok = len(partes) <= MAX_MENSAGENS and all(len(x) <= LIMITE_ANALISE * 1.2 for x in partes)
    else:
        ok = total <= LIMITE_CURTO * 1.2
    return 0 if ok else total


async def _do_zero(llm, mensagens, system, c) -> str:
    """Uma tentativa nova, inteira, quando a primeira falhou ou só falou de bastidores."""
    await asyncio.sleep(2)
    r = await llm.agir(mensagens, system=system, ferramentas=FERRAMENTAS, executar=c.executar)
    texto = sem_bastidores(limpar(r.texto))
    return texto if len(texto) >= MINIMO_RESPOSTA else ""


async def copiloto(estado: EstadoComando) -> dict:
    conversa = estado["conversa"]
    c = Copiloto(estado)
    contas = estado["contas"]
    lista = "\n".join(f"{'c' + str(i)}: {x.nome}" for i, x in enumerate(contas, 1)) or "(nenhuma)"
    ultima = ""
    if conversa.ultima_conta_id:
        idx = next((i for i, x in enumerate(contas, 1) if x.id == conversa.ultima_conta_id), None)
        if idx:
            ultima = f"Conta em discussão na conversa: c{idx} ({contas[idx - 1].nome}).\n"
    modo = conversa.modo or "mentor"
    usuario = estado["usuario"]
    system = SYSTEM.format(
        nome=usuario.nome.split()[0], hoje=f"{estado['agora']:%d/%m/%Y}", contas=lista,
        ultima=ultima, modo=modo, instrucao_modo=INSTRUCAO_MODO[modo],
        limite_curto=LIMITE_CURTO, limite_mensagem=LIMITE_ANALISE,
    )  # fmt: skip
    p = estado.get("pedido") or estado.get("pedido_pronto")
    analise = (p is not None and str(p.tipo) in ANALISE) or varias_perguntas(estado["texto"])
    mensagens = _historico_alternado(estado.get("historico", []), estado["texto"])
    llm = estado["llm"]
    try:
        r = await llm.agir(mensagens, system=system, ferramentas=FERRAMENTAS, executar=c.executar)
        entrada = "\n".join([PEQUENOS, system, *(m["content"] if isinstance(m["content"], str)
                                                 else "" for m in mensagens), *c.consultado])  # fmt: skip
        r.texto = limpar(r.texto)
        estranhos = numeros_estranhos(r.texto, entrada)
        if estranhos:
            log.warning("copiloto: números sem origem %s; refazendo", estranhos)
            correcao = [*mensagens, {"role": "assistant", "content": r.texto or "(vazio)"},
                        {"role": "user", "content": (
                            "Revisão interna (não é do gestor): estes números não vieram das "
                            f"consultas nem da conversa: {', '.join(estranhos)}. Reescreva a "
                            "resposta sem eles; consulte de novo se precisar.")}]  # fmt: skip
            r2 = await llm.agir(correcao, system=system, ferramentas=FERRAMENTAS,
                                executar=c.executar)  # fmt: skip
            entrada += "\n" + "\n".join(c.consultado)
            r.texto = tirar_linhas_sem_origem(limpar(r2.texto), entrada)
        longa = comprida_demais(r.texto, analise)
        if longa:
            log.info("copiloto: resposta longa (%s caracteres); encurtando", longa)
            # Só reescrever: o texto pronto, sem a conversa e sem consultas, para o modelo
            # não trocar a análise por "deixa eu puxar os dados".
            curta = await llm.gerar(
                [{"role": "user", "content": (
                    "Encurte a resposta abaixo, que vai para um gestor de tráfego no WhatsApp. "
                    + (f"Até 3 mensagens de até {LIMITE_ANALISE} caracteres, separadas por "
                       "uma linha só com ---" if analise
                       else f"Até {LIMITE_CURTO} caracteres") +
                    ". Mantenha os números e conclusões que mudam a decisão dele, no mesmo "
                    "tom, sem emoji e sem travessão. Use só o que está no texto. Devolva "
                    f"apenas o texto encurtado.\n\n<resposta>\n{r.texto}\n</resposta>")}],
                system="Você edita textos sem mudar o conteúdo.", max_tokens=2000,
            )  # fmt: skip
            texto = limpar(curta.texto)
            if texto and bastidores(texto):  # a versão curta piorou: fica a longa
                log.error("copiloto: versão curta falou de bastidores %s", bastidores(texto))
            elif texto:  # a versão curta vale; número que não veio da longa sai com a linha
                r.texto = tirar_linhas_sem_origem(texto, entrada + "\n" + r.texto)
        if bastidores(r.texto):
            log.error("copiloto: resposta falou de bastidores %s; refazendo",
                      bastidores(r.texto))  # fmt: skip
            refeita = await llm.agir(
                [*mensagens, {"role": "assistant", "content": r.texto},
                 {"role": "user", "content": (
                     "Revisão interna (não é do gestor): a resposta acima fala dos "
                     f"bastidores ({'; '.join(bastidores(r.texto))[:300]}). Reescreva "
                     "entregando a análise com os dados que você já consultou, como um "
                     "operador da conta falaria. Nunca mencione consultas, limites, sistema, "
                     "erro ou pedir para chamar de novo. Se faltou um dado, diga qual e o que "
                     "ele mudaria.")}],
                system=system, ferramentas=FERRAMENTAS, executar=c.executar, max_rodadas=4,
            )  # fmt: skip
            texto = limpar(refeita.texto)
            entrada += "\n" + "\n".join(c.consultado)
            if texto and not bastidores(texto):
                r.texto = tirar_linhas_sem_origem(texto, entrada + "\n" + r.texto)
        limpo = sem_bastidores(r.texto)  # última trava: frase de bastidor nunca sai
        if not limpo or (limpo != r.texto and len(limpo) < MINIMO_RESPOSTA):
            limpo = await _do_zero(llm, mensagens, system, c)  # sobrou pouco: refaz
        r.texto = limpo
    except LLMRecusou:
        log.warning("copiloto: LLM recusou")
        return {
            "saida": Saida(
                ["Não consigo ajudar com esse pedido. Me pergunte sobre as suas contas."]
            )
        }
    except Exception:
        log.exception("copiloto: falha; tentando de novo")
        try:
            r = RespostaAgente(await _do_zero(llm, mensagens, system, c), [])
        except Exception:
            log.exception("copiloto: falhou de novo")
            r = RespostaAgente("", [])
    if not r.texto:
        log.error("copiloto: sem resposta utilizável")
        return {"saida": Saida([ERRO])}
    if c.ultima_conta is None:  # sem consulta: vale a conta que a interpretação apontou
        p = estado.get("pedido") or estado.get("pedido_pronto")
        if p is not None and (p.conta or p.conta_citada):
            try:
                c._conta(p.conta or p.conta_citada)
            except ValueError:
                pass
    if c.ultima_conta is not None:
        conversa.ultima_conta_id = c.ultima_conta.id
    partes = dividir(limpar(r.texto)) or [ERRO]
    botoes = []
    pergunta = pergunta_da_verba(c, partes, estado["agora"])
    if pergunta is None:
        pergunta = pergunta_do_objetivo(c, estado, partes)
    if pergunta is None:
        pergunta = await _oferta_de_anotacao(estado, c, partes)
        botoes = oferta.BOTOES_OFERTA if pergunta else []
    if pergunta:
        partes = (
            [*partes, pergunta]
            if len(partes) < 3
            else [*partes[:-1], partes[-1] + "\n\n" + pergunta]
        )
    return {"saida": Saida(partes, botoes)}


async def _oferta_de_anotacao(
    estado: EstadoComando, c: "Copiloto", partes: list[str]
) -> str | None:
    """No máximo uma oferta por resposta, e nunca emendada em outra pergunta."""
    conta, conversa = c.ultima_conta, estado["conversa"]
    if conta is None or conversa.pendente or (partes and partes[-1].rstrip().endswith("?")):
        return None
    anotados = [x.texto for x in await fatos_vigentes(estado["session"], conta, estado["agora"])]
    f = await oferta.oferecer(estado["llm"], estado["texto"], conta, conversa, anotados)
    if f is None:
        return None
    marcar_pendente(conversa, oferta.pendente_da_oferta(f, conta), estado["agora"])
    return oferta.pergunta(f, conta)


GASTO_MINIMO_PERGUNTA = Decimal(1)  # R$ por dia: conta parada não precisa de verba


def pergunta_da_verba(c: "Copiloto", partes: list[str], agora) -> str | None:
    """Uma vez por conta: pede a verba do mês quando a conta gasta e ela não está cadastrada.

    Não pergunta se a resposta já termina com uma pergunta (uma pergunta por vez); nesse
    caso fica para a próxima vez que os números da conta saírem.
    """
    conta = c.ultima_conta
    if conta is None or conta.verba_mensal or conta.verba_perguntada_em is not None:
        return None
    ritmo = c.ritmos.get(conta.id)
    if ritmo is None or ritmo.media7 < GASTO_MINIMO_PERGUNTA:
        return None
    if partes and partes[-1].rstrip().endswith("?"):
        return None
    conta.verba_perguntada_em = agora
    return (f"Para eu acompanhar o ritmo do mês: qual a verba mensal da {conta.nome}? Se "
            "tiver meta de resultados no mês, me passa também.")  # fmt: skip


def pergunta_do_objetivo(c: "Copiloto", estado: EstadoComando, partes: list[str]) -> str | None:
    """Uma vez por conta: o objetivo principal (define o relatório diário e as análises)."""
    from agente_trafego.resumo import relatorio

    conta = c.ultima_conta
    ritmo = c.ritmos.get(conta.id) if conta is not None else None
    if not relatorio.deve_perguntar(conta, ritmo.media7 if ritmo else None):
        return None
    if estado["conversa"].pendente or (partes and partes[-1].rstrip().endswith("?")):
        return None
    conta.objetivo_perguntado_em = estado["agora"]
    marcar_pendente(estado["conversa"], relatorio.pendente_objetivo(conta), estado["agora"])
    return relatorio.pergunta_objetivo(conta, c.palpites.get(conta.id))


__all__ = ["FERRAMENTAS", "Copiloto", "copiloto", "limpar", "resumir_publico"]
