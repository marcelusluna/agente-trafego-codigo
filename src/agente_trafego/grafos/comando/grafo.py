"""Grafo de Comando, etapa 5: só leitura (ARQUITETURA.md, seção 7.2).

    interpretar ─┬─ (sem pedido) ─────────────────────────────── fim
                 ├─ respostas fixas (ajuda, alterar, modo) ─────────── fim
                 ├─ copiloto (consultas, análise, causa, conversa) ── fim
                 └─ resolver ─┬─ (pergunta ou negativa) ─────────────── fim
                              ├─ registros → preparar_confirmacao ──── fim
                              └─ listar_ensinamentos ───────────────── fim

O copiloto é a conversa de análise: lembra das últimas mensagens e decide o que consultar
com ferramentas só de leitura (ver copiloto.py). Registros seguem pelo formulário com
confirmação. Nenhum nó escreve na Meta. O único estado gravado é o da conversa e, depois de o gestor
confirmar, o ensinamento (memória do gestor).
"""

from langgraph.graph import END, START, StateGraph

from agente_trafego.db.memoria import fatos_vigentes
from agente_trafego.escrita import ajustes
from agente_trafego.grafos.comando.copiloto import copiloto
from agente_trafego.grafos.comando.estado import EstadoComando, Saida
from agente_trafego.grafos.comando.nos.interpretar import interpretar
from agente_trafego.grafos.comando.nos.registrar import preparar
from agente_trafego.grafos.comando.nos.resolver import resolver
from agente_trafego.grafos.comando.pedido import TIPOS_QUE_REGISTRAM, TipoPedido
from agente_trafego.grafos.comando.textos import AJUDA, MODO

FIXOS = {TipoPedido.AJUDA, TipoPedido.MUDAR_MODO}
COPILOTO = {TipoPedido.VISAO_GERAL, TipoPedido.CONSULTAR, TipoPedido.ANALISAR,
            TipoPedido.CAUSA, TipoPedido.CONVERSA}  # fmt: skip


async def responder_fixo(estado: EstadoComando) -> dict:
    p = estado["pedido"]
    if p.tipo == TipoPedido.MUDAR_MODO:
        modo = p.modo or ("mentor" if estado["conversa"].modo == "direto" else "direto")
        estado["conversa"].modo = modo
        return {"saida": Saida([MODO[modo]])}
    return {"saida": Saida([AJUDA])}


async def listar_ensinamentos(estado: EstadoComando) -> dict:
    conta = estado["conta"]
    fatos = await fatos_vigentes(estado["session"], conta, estado["agora"])
    if not fatos:
        return {"saida": Saida([(f"Ainda não tenho nada anotado sobre {conta.nome}. "
                                "Pode me contar o que eu devo saber dessa conta.")])}  # fmt: skip
    rotulo = {"contexto": "contexto", "protecao": "não mexer", "correcao": "correção",
              "preferencia": "preferência"}  # fmt: skip
    linhas = [f"O que você me contou sobre {conta.nome}:"]
    for f in sorted(fatos, key=lambda f: f.criado_em, reverse=True)[:15]:
        ate = f" (até {f.valido_ate:%d/%m})" if f.valido_ate else ""
        linhas.append(f"• [{rotulo.get(f.tipo.value, f.tipo.value)}] {f.texto}{ate}")
    return {"saida": Saida(["\n".join(linhas)])}


def _depois_de_interpretar(estado: EstadoComando) -> str:
    if estado.get("saida") is not None:
        return END
    if estado.get("pedido") is None:
        # Sem o formulário, o copiloto ainda responde: ele lê a mensagem e consulta sozinho.
        return "copiloto" if estado.get("sem_formulario") else END
    tipo = estado["pedido"].tipo
    if tipo in FIXOS:
        return "responder_fixo"
    return "copiloto" if tipo in COPILOTO else "resolver"


def _depois_de_resolver(estado: EstadoComando) -> str:
    if estado.get("saida") is not None:
        return END
    tipo = estado["pedido"].tipo
    if tipo == TipoPedido.OPINIAO and estado["texto"].rstrip().endswith("?"):
        return "copiloto"  # pergunta sobre uma sugestão é conversa, não registro de opinião
    if tipo == TipoPedido.ALTERAR:
        return "propor_ajuste"
    if tipo in TIPOS_QUE_REGISTRAM:
        return "preparar_confirmacao"
    if tipo == TipoPedido.LISTAR_ENSINAMENTOS:
        return "listar_ensinamentos"
    return "copiloto"  # pedido de análise vindo de uma pergunta respondida


def construir():
    g = StateGraph(EstadoComando)
    g.add_node("interpretar", interpretar)
    g.add_node("responder_fixo", responder_fixo)
    g.add_node("resolver", resolver)
    g.add_node("preparar_confirmacao", preparar)
    g.add_node("listar_ensinamentos", listar_ensinamentos)
    g.add_node("copiloto", copiloto)
    g.add_node("propor_ajuste", ajustes.propor)
    g.add_edge(START, "interpretar")
    g.add_conditional_edges("interpretar", _depois_de_interpretar)
    g.add_conditional_edges("resolver", _depois_de_resolver)
    for fim in ("responder_fixo", "preparar_confirmacao", "listar_ensinamentos", "copiloto",
                "propor_ajuste"):  # fmt: skip
        g.add_edge(fim, END)
    return g.compile()


GRAFO = construir()
