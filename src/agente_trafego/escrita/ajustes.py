"""Ajustes no que já está rodando (fase E): pausar, reativar, mudar orçamento e duplicar.

O pedido chega pelo Grafo de Comando (tipo `alterar`, já com conta e objeto resolvidos).
Aqui sai a proposta com a análise que um sênior faria antes de mexer, a confirmação por
botão e a execução com as mesmas travas da subida de criativo. Depois de executar, o
botão Desfazer vale 30 minutos (pausar, reativar e orçamento).

Política (seção 8.6) num pedido do próprio gestor: teto diário, teto mensal e conta não
ativa bloqueiam; aumento acima do limite, aprendizado e intervalo mínimo viram aviso na
proposta, porque quem decide é ele.
"""

import logging
import uuid
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.contas import regras_vigentes
from agente_trafego.db.conversa import obter_conversa, pendente_valido
from agente_trafego.db.leitura_decisao import montar_dados
from agente_trafego.db.models import AcaoExecutada, ContaAnuncio, Conversa, Papel, StatusAcao
from agente_trafego.decisao.acoes import barrada_pelo_gestor, portador_da_verba
from agente_trafego.decisao.metricas import Totais, agregar, janela
from agente_trafego.decisao.politica import Acao, TipoAcao, violacoes
from agente_trafego.decisao.tipos import CENTAVO, DadosConta, Objeto, Tipo
from agente_trafego.escrita.analise import cpa_da_conta, rotulo
from agente_trafego.escrita.comum import (
    DESLIGADA,
    SO_CONSULTA,
    conta_ativa,
    deps,
    escrita_ativa,
    link_gerenciador,
    marcar,
    travar_conta,
)
from agente_trafego.escrita.criativo import _automacoes
from agente_trafego.grafos.comando.estado import Botao, Saida
from agente_trafego.grafos.comando.numeros import reais
from agente_trafego.integracoes.base import ObjetoRef, StatusObjeto, TipoObjeto
from agente_trafego.integracoes.meta.conexao import token_do_usuario

log = logging.getLogger(__name__)

CONFIRMAR, CANCELAR, DESFAZER = "ajuste:confirmar", "ajuste:cancelar", "ajuste:desfazer"
BOTOES = [Botao(CONFIRMAR, "Confirmar"), Botao(CANCELAR, "Cancelar")]
JANELA_DESFAZER = timedelta(minutes=30)
AUMENTO_SEGURO = Decimal("0.20")  # acima disso a Meta tende a reiniciar o aprendizado
USO_BAIXO = Decimal("0.70")

NOME_TIPO = {"anuncio": "anúncio", "conjunto": "conjunto", "campanha": "campanha"}
VENCEU = "Essa confirmação venceu (vale 15 minutos) e não mudei nada. Me pede de novo."
CANCELADO = "Cancelado, não mudei nada."
NAO_FACO = ("Por aqui eu pauso, reativo, mudo orçamento e duplico anúncio ou conjunto. Criar "
            "campanha do zero e trocar público ainda não; para subir anúncio novo, me manda "
            "a foto ou o vídeo.")  # fmt: skip


class Recusa(Exception):
    """Motivo conhecido para não executar, já escrito para o gestor."""


def em_andamento(conversa: Conversa, texto: str, agora: datetime) -> bool:
    pend = pendente_valido(conversa, agora)
    return texto.startswith("ajuste:") or bool(pend and pend.get("tipo") == "ajuste")


def _nome(o: Objeto) -> str:
    return f'{NOME_TIPO[o.tipo.value]} "{o.nome}"'


def _totais(dados: DadosConta, o: Objeto, dias: int = 7) -> Totais:
    return agregar(dados.dias, *janela(dados.hoje, dias), o.tipo).get(o.id, Totais())


def _numeros(t: Totais, evento: str | None, cpa_conta: Decimal | None, dias: int) -> str:
    if not t.gasto:
        return f"não gastou nada nos últimos {dias} dias"
    base = f"gastou {reais(t.gasto)} nos últimos {dias} dias"
    if not t.conversoes:
        return f"{base} sem nenhum resultado"
    cpa = t.gasto / t.conversoes
    media = f", contra {reais(cpa_conta)} na média da conta" if cpa_conta else ""
    return (f"{base} e trouxe {t.conversoes:.0f} {rotulo(evento, plural=True)} "
            f"({reais(cpa)} por {rotulo(evento)}, custo por resultado{media})")  # fmt: skip


def _melhor_entre_irmaos(dados: DadosConta, o: Objeto) -> bool:
    """É o objeto ativo que mais traz resultado entre os do mesmo pai (ou da conta)."""
    irmaos = [x for x in dados.objetos if x.tipo == o.tipo and x.ativo and x.pai_id == o.pai_id]
    if len(irmaos) < 2:
        return False
    tot = {x.id: _totais(dados, x).conversoes for x in irmaos}
    return tot.get(o.id, 0) > 0 and tot[o.id] == max(tot.values())


async def _criado_pela_ia(session: AsyncSession, conta: ContaAnuncio, objeto_id: str) -> bool:
    return await session.scalar(
        select(AcaoExecutada.id).where(
            AcaoExecutada.organizacao_id == conta.organizacao_id,
            AcaoExecutada.conta_id == conta.id,
            AcaoExecutada.objeto_externo_id == objeto_id,
            AcaoExecutada.tipo.in_(("criar_anuncio", "duplicar")),
        ).limit(1)
    ) is not None  # fmt: skip


# --- proposta (nó do Grafo de Comando) ---


async def propor(estado) -> dict:
    """Nó `propor_ajuste`: conta e objeto já resolvidos pelo `resolver`."""
    return {"saida": await _propor(estado)}


async def _propor(estado) -> Saida:
    p, conta, objeto = estado["pedido"], estado["conta"], estado.get("objeto")
    usuario, session, agora = estado["usuario"], estado["session"], estado["agora"]
    if not p.acao:
        return Saida([NAO_FACO])
    if not escrita_ativa(estado.get("ctx")):
        return Saida([DESLIGADA])
    if usuario.papel == Papel.ASSISTENTE:
        return Saida([SO_CONSULTA])
    if objeto is None:
        verbo = {"pausar": "pausar", "reativar": "reativar", "orcamento": "mudar o orçamento de",
                 "duplicar": "duplicar"}[p.acao]  # fmt: skip
        return Saida([(f"O que você quer {verbo}? Me diz o nome do anúncio, conjunto ou "
                      "campanha como aparece no Gerenciador.")])  # fmt: skip
    dados, _ = await montar_dados(session, conta, agora=agora)
    o = dados.objeto(objeto["externo_id"])
    if o is None:
        return Saida([(f'Não achei "{objeto["nome"]}" nos dados da conta. Me manda o nome como '
                      "aparece no Gerenciador?")])  # fmt: skip
    pend: dict[str, Any] = {
        "tipo": "ajuste", "etapa": "confirmar", "chave": uuid.uuid4().hex, "acao": p.acao,
        "conta_id": str(conta.id), "conta_externa": conta.conta_externa_id,
        "objeto": {"id": o.id, "nome": o.nome, "tipo": o.tipo.value},
    }  # fmt: skip
    try:
        if p.acao == "pausar":
            textos = _propor_pausa(dados, o)
        elif p.acao == "reativar":
            textos = await _propor_reativar(session, conta, dados, o)
        elif p.acao == "orcamento":
            regras = await regras_vigentes(session, organizacao_id=conta.organizacao_id,
                                           conta_id=conta.id)  # fmt: skip
            textos = _propor_orcamento(dados, o, p, regras, pend)
        else:
            textos = _propor_duplicar(dados, o)
    except Recusa as e:
        return Saida([str(e)])
    marcar(estado["conversa"], pend, agora)
    return Saida(textos, botoes=BOTOES)


def _propor_pausa(dados: DadosConta, o: Objeto) -> list[str]:
    if not o.ativo:
        raise Recusa(f"O {_nome(o)} já não está rodando.")
    evento, cpa_conta = dados.evento_conversao, cpa_da_conta(dados)
    abre = f"Pausar o {_nome(o)}. Ele {_numeros(_totais(dados, o), evento, cpa_conta, 7)}."
    avisos = []
    protegido = barrada_pelo_gestor(Acao(TipoAcao.PAUSAR, o.id, ""), dados)
    if protegido:
        motivo = protegido.split("(", 1)[-1].rstrip(")")
        avisos.append(f"Você tinha me pedido para não mexer nele ({motivo}). Se confirmar, "
                      "eu pauso mesmo assim.")  # fmt: skip
    if o.tipo == Tipo.ANUNCIO and o.pai_id:
        ativos = [x for x in dados.filhos(o.pai_id) if x.tipo == Tipo.ANUNCIO and x.ativo]
        if len(ativos) == 1:
            avisos.append("É o único anúncio ativo do conjunto: pausar ele para o conjunto "
                          "inteiro.")  # fmt: skip
    if _melhor_entre_irmaos(dados, o):
        avisos.append(f"Atenção: é o que mais traz {rotulo(evento, plural=True)} entre os "
                      f"{NOME_TIPO[o.tipo.value]}s ativos dele. Tem certeza?")  # fmt: skip
    fecha = "Confirma a pausa?"
    return [abre, " ".join([*avisos, fecha])] if avisos else [f"{abre} {fecha}"]


async def _propor_reativar(session, conta, dados: DadosConta, o: Objeto) -> list[str]:
    if o.ativo:
        raise Recusa(f"O {_nome(o)} já está ativo.")
    if o.tipo == Tipo.ANUNCIO and await _criado_pela_ia(session, conta, o.id):
        raise Recusa(f"O {_nome(o)} foi criado por mim. Ativar anúncio novo fica com você no "
                     "Gerenciador, por segurança, nesta fase.")  # fmt: skip
    evento = dados.evento_conversao
    t = _totais(dados, o, dias=30)
    historico = (f"Nos últimos 30 dias ele {_numeros(t, evento, cpa_da_conta(dados), 30)}."
                 if t.gasto else "Não tenho gasto dele nos últimos 30 dias.")  # fmt: skip
    abre = f"Reativar o {_nome(o)}. {historico}"
    pai = dados.objeto(o.pai_id) if o.pai_id else None
    if pai is not None and not pai.ativo:
        abre += (f" O {_nome(pai)} está pausado, então ele só entrega quando o "
                 f"{NOME_TIPO[pai.tipo.value]} voltar.")  # fmt: skip
    return [f"{abre} Confirma?"]


def _novo_orcamento(atual: Decimal, p) -> Decimal:
    if p.orcamento_valor is not None:
        novo = Decimal(str(p.orcamento_valor))
    elif p.orcamento_percentual is not None:
        novo = atual * (1 + Decimal(str(p.orcamento_percentual)) / 100)
    else:
        raise Recusa("Qual o novo orçamento por dia? Pode ser em reais (R$ 50) ou em "
                     "porcentagem (sobe 20%).")  # fmt: skip
    novo = novo.quantize(CENTAVO, rounding=ROUND_HALF_UP)
    if novo <= 0:
        raise Recusa("O orçamento precisa ser maior que zero.")
    return novo


def _propor_orcamento(dados: DadosConta, o: Objeto, p, regras, pend: dict) -> list[str]:
    if o.tipo == Tipo.ANUNCIO:
        portador = portador_da_verba(dados, o.pai_id) if o.pai_id else None
    elif o.tipo == Tipo.CONJUNTO:
        portador = portador_da_verba(dados, o.id)
    else:
        portador = o if o.orcamento is not None else None
    if portador is None:
        raise Recusa(f"A verba do {_nome(o)} fica nos conjuntos (orçamento por conjunto). Me "
                     "diz em qual conjunto mudar.")  # fmt: skip
    atual = portador.orcamento
    novo = _novo_orcamento(atual, p)
    if novo == atual:
        raise Recusa(f"O {_nome(portador)} já está com {reais(atual)} por dia.")
    pend["alvo"] = {"id": portador.id, "nome": portador.nome, "tipo": portador.tipo.value}
    pend["valor_antes"], pend["valor_novo"] = str(atual), str(novo)
    evento = dados.evento_conversao
    linhas = [(f"Mudar o orçamento do {_nome(portador)} de {reais(atual)} para {reais(novo)} "
              "por dia.")]  # fmt: skip
    if portador.id != o.id:
        linhas.append(f"A verba do {_nome(o)} fica nesse {NOME_TIPO[portador.tipo.value]}, "
                      "então a mudança vale para tudo o que está dentro dele.")  # fmt: skip
    avisos = []
    if regras is not None:
        erros = violacoes(Acao(TipoAcao.AJUSTAR_ORCAMENTO, portador.id, "", atual, novo),
                          dados, regras)  # fmt: skip
        duros = [e for e in erros if e[:2] in ("1:", "2:", "6:")]
        if duros:
            motivo = {"1:": f"passa do teto diário da conta ({reais(regras.teto_orcamento_diario)})",
                      "2:": "a projeção do mês passa do teto mensal da conta",
                      "6:": "a conta não está ativa ou tem problema de pagamento"}[duros[0][:2]]  # fmt: skip
            raise Recusa(f"Não dá para mudar para {reais(novo)}: {motivo}. Se o limite mudou, "
                         "me fala o novo que eu anoto.")  # fmt: skip
        if any(e.startswith("5:") for e in erros):
            avisos.append(f"Esse orçamento mudou há menos de {regras.intervalo_min_entre_ajustes_h} "
                          "horas; mexer de novo tão cedo atrapalha a leitura do resultado.")  # fmt: skip
    subida = (novo - atual) / atual
    if subida > AUMENTO_SEGURO:
        etapa = (atual * (1 + AUMENTO_SEGURO)).quantize(CENTAVO)
        avisos.append(f"Subir {subida:.0%} de uma vez tende a fazer a Meta reiniciar o "
                      f"aprendizado. O mais seguro é ir para {reais(etapa)} agora e o resto em "
                      "2 ou 3 dias.")  # fmt: skip
    if portador.em_aprendizado:
        avisos.append("Ele está em aprendizado: mudar a verba agora pode prolongar essa fase.")
    t = _totais(dados, portador, 3)
    uso = (t.gasto / 3) / atual if atual else None
    if novo > atual and uso is not None and uso < USO_BAIXO:
        avisos.append(f"Hoje ele só gasta {uso:.0%} do orçamento atual; subir a verba pode não "
                      "mudar a entrega.")  # fmt: skip
    t7 = _totais(dados, portador)
    if t7.conversoes and t7.gasto:
        cpa = t7.gasto / t7.conversoes
        linhas.append(f"No custo atual ({reais(cpa)} por {rotulo(evento)}), sai de cerca de "
                      f"{atual / cpa:.0f} para {novo / cpa:.0f} {rotulo(evento, plural=True)} por "
                      "dia, se o custo se mantiver.")  # fmt: skip
    textos = [" ".join(linhas)]
    textos.append(" ".join([*avisos, "Confirma?"]))
    return textos


def _propor_duplicar(dados: DadosConta, o: Objeto) -> list[str]:
    if o.tipo == Tipo.CAMPANHA:
        raise Recusa("Duplicar campanha inteira ainda não faço; consigo duplicar um conjunto "
                     "(com os anúncios) ou um anúncio.")  # fmt: skip
    evento = dados.evento_conversao
    abre = (f"Duplicar o {_nome(o)}. A cópia nasce pausada, ao lado do original. Ele "
            f"{_numeros(_totais(dados, o), evento, cpa_da_conta(dados), 7)}.")  # fmt: skip
    if o.tipo == Tipo.CONJUNTO:
        aviso = ("A cópia tem o mesmo público e entra no mesmo leilão que o original: as duas "
                 "disputam as mesmas pessoas. Vale mudar o público ou a região da cópia antes "
                 "de ativar.")  # fmt: skip
    else:
        ativos = [x for x in dados.filhos(o.pai_id) if x.tipo == Tipo.ANUNCIO and x.ativo]
        aviso = (f"O conjunto já tem {len(ativos)} anúncios ativos; a cópia, quando ativada, "
                 "divide a mesma verba.")  # fmt: skip
    return [abre, f"{aviso} Confirma?"]


# --- respostas do gestor e execução ---


async def responder(session, usuario, texto: str, *, agora: datetime, ctx) -> Saida | None:
    conversa = await obter_conversa(session, usuario)
    pend = pendente_valido(conversa, agora)
    if not pend or pend.get("tipo") != "ajuste":
        return Saida([VENCEU]) if texto.startswith("ajuste:") else None
    if pend.get("etapa") == "desfeito":
        if texto.startswith("ajuste:"):
            return Saida(["Isso já foi desfeito. Não repeti."])
        return None
    if pend.get("etapa") == "feito":
        if texto == DESFAZER:
            return await _executar(session, usuario, conversa, pend, agora, ctx, desfazer=True)
        if texto == CONFIRMAR:
            return Saida(["Isso já foi feito. Não repeti."])
        return None if not texto.startswith("ajuste:") else Saida([VENCEU])
    if texto == CANCELAR:
        marcar(conversa, None, agora)
        return Saida([CANCELADO])
    if texto == CONFIRMAR:
        return await _executar(session, usuario, conversa, pend, agora, ctx)
    marcar(conversa, None, agora)  # mudou de assunto: a proposta fica para trás
    return None


def _ref(info: dict) -> ObjetoRef:
    return ObjetoRef(TipoObjeto(info["tipo"]), info["id"])


async def _executar(session, usuario, conversa, pend, agora, ctx, desfazer=False) -> Saida:
    if not escrita_ativa(ctx):
        marcar(conversa, None, agora)
        return Saida([DESLIGADA])
    if usuario.papel == Papel.ASSISTENTE:
        marcar(conversa, None, agora)
        return Saida([SO_CONSULTA])
    conta = await conta_ativa(session, usuario, pend["conta_id"])
    if conta is None:
        marcar(conversa, None, agora)
        return Saida([("Você não tem mais acesso a essa conta, ou ela não está ativa. Não "
                      "mudei nada.")])  # fmt: skip
    await travar_conta(session, conta)
    chave = pend["chave"] + (":desfazer" if desfazer else "")
    anterior = await session.scalar(
        select(AcaoExecutada).where(AcaoExecutada.chave_idempotencia == chave)
    )
    if anterior is not None:
        return Saida(["Isso já foi feito. Não repeti."])
    acao_nome = pend["acao"] if not desfazer else f"desfazer_{pend['acao']}"
    acao = AcaoExecutada(
        organizacao_id=usuario.organizacao_id, chave_idempotencia=chave, conta_id=conta.id,
        tipo=acao_nome, origem="comando", pedido_por=usuario.id,
        pedido={k: pend.get(k) for k in ("acao", "objeto", "alvo", "valor_antes", "valor_novo")},
        estado_depois={}, status=StatusAcao.EM_ANDAMENTO,
    )  # fmt: skip
    session.add(acao)
    await session.flush()
    feito: dict[str, Any] = {}
    try:
        cifrador, fabrica = deps(ctx)
        meta = fabrica(await token_do_usuario(session, usuario, cifrador))
        saida = await _aplicar(meta, pend, feito, desfazer)
        acao.status = StatusAcao.OK if feito.get("conferido") else StatusAcao.DIVERGENTE
        acao.objeto_externo_id = feito.get("objeto_id")
    except Recusa as e:
        acao.status, acao.erro = StatusAcao.BLOQUEADA, str(e)
        saida = Saida([str(e)])
    except Exception as e:
        log.exception("falha ao executar ajuste (acao=%s)", acao.id)
        acao.status, acao.erro = StatusAcao.FALHOU, str(e)[:2000]
        saida = Saida(
            [f"Não consegui fazer e nada mudou na conta. A Meta respondeu: {str(e)[:200]}"]
        )
    acao.estado_antes, acao.estado_depois = feito.pop("antes", None), feito
    await session.flush()
    pode_desfazer = (not desfazer and acao.status == StatusAcao.OK
                     and pend["acao"] in ("pausar", "reativar", "orcamento"))  # fmt: skip
    if pode_desfazer:
        pend["etapa"] = "feito"
        marcar(conversa, pend, agora, validade=JANELA_DESFAZER)
        saida.botoes = [Botao(DESFAZER, "Desfazer")]
    elif desfazer and acao.status == StatusAcao.OK:
        pend["etapa"] = "desfeito"  # um segundo toque no Desfazer não repete
        marcar(conversa, pend, agora, validade=JANELA_DESFAZER)
    else:
        marcar(conversa, None, agora)
    return saida


async def _aplicar(meta, pend: dict, feito: dict, desfazer: bool) -> Saida:
    acao, o = pend["acao"], pend["objeto"]
    nome = f'{NOME_TIPO[o["tipo"]]} "{o["nome"]}"'
    link = ("Ver no Gerenciador", link_gerenciador(pend["conta_externa"], o["tipo"], o["id"]))
    if acao in ("pausar", "reativar"):
        quer = (acao == "reativar") != desfazer  # desfazer a pausa é reativar, e vice-versa
        alvo = "ACTIVE" if quer else "PAUSED"
        ref = _ref(o)
        feito["antes"] = await meta.estado_objeto(ref)
        await meta.alterar_status(ref, StatusObjeto.ATIVO if quer else StatusObjeto.PAUSADO)
        depois = await meta.estado_objeto(ref)
        feito.update(objeto_id=o["id"], status=depois.get("status"),
                     conferido=depois.get("status") == alvo)  # fmt: skip
        if not feito["conferido"]:
            return Saida([(f"Pedi para a Meta, mas o {nome} aparece como {depois.get('status')}. "
                          "Confere no Gerenciador.")], link=link)  # fmt: skip
        if desfazer:
            return Saida([f"Desfeito: o {nome} está {'ativo' if quer else 'pausado'} de novo."])
        if quer:
            return Saida([(f"Reativei o {nome}. Ele volta a entregar em alguns minutos. Se "
                          "mudar de ideia, toca em Desfazer nos próximos 30 minutos.")])  # fmt: skip
        return Saida([(f"Pausei o {nome}. Se mudar de ideia, toca em Desfazer nos próximos 30 "
                      "minutos.")])  # fmt: skip
    if acao == "orcamento":
        alvo = pend["alvo"]
        ref = _ref(alvo)
        esperado = Decimal(pend["valor_novo"] if desfazer else pend["valor_antes"])
        destino = Decimal(pend["valor_antes"] if desfazer else pend["valor_novo"])
        feito["antes"] = atual = await meta.estado_objeto(ref)
        if atual.get("orcamento") is None or Decimal(atual["orcamento"]) != esperado:
            raise Recusa(f"O orçamento do {NOME_TIPO[alvo['tipo']]} \"{alvo['nome']}\" mudou "
                         f"desde a proposta (agora {reais(atual.get('orcamento'))}). Não mexi; "
                         "me pede de novo com o valor que você quer.")  # fmt: skip
        await meta.alterar_orcamento(ref, destino)
        depois = await meta.estado_objeto(ref)
        feito.update(objeto_id=alvo["id"], orcamento=depois.get("orcamento"),
                     conferido=depois.get("orcamento") is not None
                     and Decimal(depois["orcamento"]) == destino)  # fmt: skip
        nome_alvo = f'{NOME_TIPO[alvo["tipo"]]} "{alvo["nome"]}"'
        if not feito["conferido"]:
            return Saida([(f"Pedi para a Meta, mas o {nome_alvo} aparece com "
                          f"{reais(depois.get('orcamento'))}. Confere no Gerenciador.")])  # fmt: skip
        if desfazer:
            return Saida([f"Desfeito: o {nome_alvo} voltou para {reais(destino)} por dia."])
        return Saida([(f"Mudei o orçamento do {nome_alvo} de {reais(esperado)} para "
                      f"{reais(destino)} por dia. Se mudar de ideia, toca em Desfazer nos "
                      "próximos 30 minutos.")])  # fmt: skip
    # duplicar
    copia = await meta.duplicar(_ref(o))
    estado = await meta.estado_objeto(ObjetoRef(TipoObjeto(o["tipo"]), copia))
    feito.update(objeto_id=copia, status=estado.get("status"),
                 conferido=estado.get("status") == "PAUSED")  # fmt: skip
    link = ("Ver no Gerenciador", link_gerenciador(pend["conta_externa"], o["tipo"], copia))
    textos = []
    if o["tipo"] == "anuncio":
        ligadas = await _automacoes(meta, copia)
        feito["automacoes_ligadas"] = ligadas
        if ligadas:
            textos.append(f"O anúncio original tem recursos automáticos da Meta ligados, e a "
                          f"cópia herdou: {', '.join(ligadas)}. Se não foi escolha sua, "
                          "desliga em Criativo Advantage+ antes de ativar.")  # fmt: skip
    return Saida([(f"Dupliquei o {nome}. A cópia está pausada ao lado do original; ative no "
                  "Gerenciador quando quiser."), *textos], link=link)  # fmt: skip
