"""Nós de registro: o gestor ensina, protege, opina, corrige ou informa venda. Sem LLM.

Nada é gravado direto: a IA repete o que entendeu e pede confirmação (guardrail 7). Um
erro de interpretação vira, no máximo, uma pergunta que o gestor recusa. A confirmação
fica pendente em `conversas` por 30 minutos; "sim" (ou o botão) grava pelo mesmo caminho
do `scripts/ensinar.py`, que confere de novo o acesso à conta.
"""

from datetime import UTC, date, datetime, time
from decimal import Decimal

from agente_trafego.db.contas import ErroCadastro, SemPermissao
from agente_trafego.db.conversa import marcar_pendente
from agente_trafego.db.memoria import (
    exigir_acesso,
    registrar_fato,
    registrar_opiniao,
    registrar_venda,
)
from agente_trafego.db.models import ContaAnuncio, DecisaoGestor, TipoFato
from agente_trafego.fuso import fuso_da_conta
from agente_trafego.grafos.comando.estado import Botao, EstadoComando, Saida
from agente_trafego.grafos.comando.ferramentas import data_limite
from agente_trafego.grafos.comando.numeros import inteiro, reais
from agente_trafego.grafos.comando.pedido import Pedido, TipoPedido
from agente_trafego.grafos.comando.textos import SUGESTAO_LEGIVEL

BOTOES = [Botao("confirmar", "Confirmar"), Botao("cancelar", "Cancelar")]
SIM = {"sim", "s", "ok", "confirmo", "confirmar", "confirma", "pode", "isso", "certo", "beleza",
       "manda", "pode anotar", "anotar", "anota", "fechado", "👍"}  # fmt: skip
NAO = {"nao", "não", "n", "cancelar", "cancela", "deixa", "esquece"}
ROTULO_TIPO = {"campanha": "a campanha", "conjunto": "o conjunto", "anuncio": "o anúncio"}


def resposta_confirmacao(texto: str) -> bool | None:
    t = texto.strip().lower().rstrip("!.")
    if t in SIM or t == "confirmar":
        return True
    if t in NAO or t == "cancelar":
        return False
    return None


def _hoje(conta: ContaAnuncio, agora: datetime) -> date:
    return agora.astimezone(fuso_da_conta(conta)).date()


def _ate(pedido: Pedido, conta: ContaAnuncio, agora: datetime) -> date | None:
    return data_limite(pedido.ate, _hoje(conta, agora))


def _confirmacao(estado: EstadoComando) -> tuple[str | None, str | None]:
    """(texto de confirmação, ou pergunta sobre o que falta)."""
    p, conta, obj = estado["pedido"], estado["conta"], estado.get("objeto")
    ate = _ate(p, conta, estado["agora"])
    alvo = f'{ROTULO_TIPO[obj["tipo"]]} "{obj["nome"]}"' if obj else None
    ate_txt = f" até {ate:%d/%m/%Y}" if ate else ""
    if p.tipo in (TipoPedido.ENSINAR, TipoPedido.CORRIGIR):
        if not p.texto:
            return None, "O que você quer que eu anote?"
        escopo = f"o cliente da conta {conta.nome}" if p.do_cliente else f"a conta {conta.nome}"
        rotulo = "a correção" if p.tipo == TipoPedido.CORRIGIR else "sobre " + escopo
        return f'Vou anotar {rotulo}: "{p.texto}"{ate_txt}. Confirma?', None
    if p.tipo == TipoPedido.PROTEGER:
        if not obj:
            return None, "Qual campanha, conjunto ou anúncio você quer que eu não mexa?"
        motivo = f' Motivo: "{p.texto}".' if p.texto else ""
        return (f"Vou proteger {alvo} na conta {conta.nome}: não sugiro nada nele, nem pausa "
                f"no que está acima dele, {('até ' + f'{ate:%d/%m/%Y}') if ate else 'até você pedir'}."
                f"{motivo} Confirma?"), None  # fmt: skip
    if p.tipo == TipoPedido.OPINIAO:
        if not p.sugestao:
            return (
                None,
                "Sobre qual sugestão: pausar, aumentar verba, reduzir verba ou trocar criativo?",
            )
        if not p.texto:
            return None, "Qual o motivo? Eu uso isso para ajustar as próximas sugestões."
        decisao = {"concorda": "concorda", "discorda": "discorda", "ajusta": "quer ajustar"}[
            p.decisao or "discorda"
        ]
        efeito = (" Não sugiro isso nele de novo pelos próximos 7 dias."
                  if (p.decisao or "discorda") == "discorda" and obj else "")  # fmt: skip
        onde = f" em {alvo}" if alvo else ""
        return (f"Vou registrar que você {decisao} de {SUGESTAO_LEGIVEL[p.sugestao]}{onde} "
                f"(conta {conta.nome}): \"{p.texto}\".{efeito} Confirma?"), None  # fmt: skip
    if p.tipo == TipoPedido.VENDA:
        if not p.quantidade or p.quantidade <= 0:
            return None, "Quantas vendas foram?"
        valor = f" somando {reais(p.valor)}" if p.valor else ""
        data = data_limite(p.data, _hoje(conta, estado["agora"])) or _hoje(conta, estado["agora"])
        camp = f' da campanha "{obj["nome"]}"' if obj else ""
        return (f"Vou registrar {inteiro(p.quantidade)} venda(s){valor}{camp} em "
                f"{data:%d/%m/%Y} na conta {conta.nome}. Confirma?"), None  # fmt: skip
    if p.tipo == TipoPedido.VERBA:
        verba = p.valor if p.valor and p.valor > 0 else None
        meta = p.quantidade if p.quantidade and p.quantidade > 0 else None
        if not verba and not meta:
            return None, (f"Qual a verba do mês da conta {conta.nome}? Se tiver meta de "
                          "resultados no mês, me passa também.")  # fmt: skip
        partes = []
        if verba:
            partes.append(f"verba de {reais(verba)} por mês")
        if meta:
            partes.append(f"meta de {inteiro(meta)} resultados no mês")
        return (f"Vou anotar para a conta {conta.nome}: {' e '.join(partes)}. A partir daí "
                "eu acompanho o ritmo e aviso no resumo da manhã se for estourar, sobrar ou "
                "ficar abaixo da meta. Confirma?"), None  # fmt: skip
    return None, None


async def preparar(estado: EstadoComando) -> dict:
    texto, falta = _confirmacao(estado)
    if falta:
        return {"saida": Saida([falta])}
    obj = estado.get("objeto")
    marcar_pendente(
        estado["conversa"],
        {
            "tipo": "confirmar",
            "pedido": estado["pedido"].model_dump(mode="json"),
            "conta_id": str(estado["conta"].id),
            "objeto": obj,
        },
        estado["agora"],
    )
    return {"saida": Saida([texto], BOTOES)}


def _fim_do_dia(d: date | None, conta: ContaAnuncio) -> datetime | None:
    if d is None:
        return None
    return datetime.combine(d, time(23, 59, 59), fuso_da_conta(conta)).astimezone(UTC)


async def gravar(estado: EstadoComando, pendente: dict, conta: ContaAnuncio) -> Saida:
    """Executa o registro confirmado. Devolve a mensagem para o gestor."""
    p = Pedido.model_validate(pendente["pedido"])
    obj = pendente.get("objeto")
    s, usuario, agora = estado["session"], estado["usuario"], estado["agora"]
    externo = obj["externo_id"] if obj else None
    try:
        if p.tipo in (TipoPedido.ENSINAR, TipoPedido.CORRIGIR, TipoPedido.PROTEGER):
            tipo = {TipoPedido.ENSINAR: TipoFato.CONTEXTO, TipoPedido.CORRIGIR: TipoFato.CORRECAO,
                    TipoPedido.PROTEGER: TipoFato.PROTECAO}[p.tipo]  # fmt: skip
            texto = p.texto or (f"não mexer em {obj['nome']}" if obj else "")
            await registrar_fato(
                s, usuario=usuario, conta=conta, tipo=tipo, texto=texto,
                objeto_externo_id=externo, valido_ate=_fim_do_dia(_ate(p, conta, agora), conta),
                do_cliente=p.do_cliente and p.tipo == TipoPedido.ENSINAR, canal="whatsapp",
            )  # fmt: skip
        elif p.tipo == TipoPedido.OPINIAO:
            await registrar_opiniao(
                s, usuario=usuario, conta=conta, tipo_sugestao=p.sugestao,
                decisao=DecisaoGestor(p.decisao or "discorda"), motivo=p.texto or "",
                objeto_externo_id=externo,
            )  # fmt: skip
        elif p.tipo == TipoPedido.VERBA:
            await exigir_acesso(s, usuario, conta)
            if p.valor and p.valor > 0:
                conta.verba_mensal = Decimal(str(p.valor)).quantize(Decimal("0.01"))
            if p.quantidade and p.quantidade > 0:
                conta.meta_resultados_mes = p.quantidade
            conta.verba_definida_por_id, conta.verba_definida_em = usuario.id, agora
            return Saida([("Anotado. Vou acompanhar o ritmo do mês dessa conta e te aviso no "
                          "resumo da manhã quando precisar.")])  # fmt: skip
        elif p.tipo == TipoPedido.VENDA:
            hoje = _hoje(conta, agora)
            await registrar_venda(
                s, usuario=usuario, conta=conta, quantidade=p.quantidade,
                valor=Decimal(str(p.valor)) if p.valor else None,
                data=data_limite(p.data, hoje) or hoje, campanha_externo_id=externo,
            )  # fmt: skip
    except (ErroCadastro, SemPermissao) as e:
        return Saida([f"Não consegui anotar: {e}."])
    return Saida(["Anotado. Vou levar isso em conta nas próximas análises desta conta."])
