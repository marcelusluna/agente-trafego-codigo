"""Acompanhamento dos problemas: solução, prazo, retorno e a próxima opção.

Todo problema do resumo da manhã vem com uma solução (o degrau 0, que já está no texto
do item). O gestor escolhe:
- "Vou resolver" (ou Pausar): a IA anota e marca o dia de conferir;
- "Outra opção": a IA mostra o degrau seguinte da escada daquele problema.

No dia marcado, o resumo da manhã confere com a mesma detecção do dia:
- o problema sumiu: "resolvido" e encerra;
- continua: diz o que mudou (o custo de antes e o de agora) e traz o próximo degrau;
- acabou a escada: diz isso, aponta o que está fora dos anúncios e encerra.

Enquanto o acompanhamento está aberto, o mesmo problema não volta como alerta novo.
Combinados feitos na conversa (tipo "livre") não têm detecção: no dia, a IA pergunta se
resolveu, com os botões Resolveu e Não resolveu.

`montar` (envio.py) só lê; as mudanças vão em `Item.acomp` e são gravadas por
`aplicar` quando o resumo é de fato enviado (a prévia não mexe em nada).
"""

import re
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.models import Acompanhamento, ContaAnuncio, Usuario
from agente_trafego.decisao.tipos import DadosConta
from agente_trafego.escrita.analise import rotulo
from agente_trafego.grafos.comando.estado import Botao, Saida
from agente_trafego.grafos.comando.numeros import reais
from agente_trafego.resumo.deteccao import Item, custo_recente

DIAS_PROPOSTO = 7  # opção mostrada e não escolhida deixa de segurar o alerta depois disso
PRIORIDADE_RETORNO = Decimal(10) ** 9  # retorno combinado vem antes dos alertas novos


@dataclass(frozen=True)
class Degrau:
    rotulo: str  # curto, para o retorno ("pausar o anúncio que mais puxava o custo")
    texto: str | None  # a recomendação completa; None no degrau 0 (está no texto do item)
    prazo: int  # dias até conferir


ESCADAS: dict[str, list[Degrau]] = {
    "custo_alto": [
        Degrau("pausar o anúncio que mais puxava o custo", None, 3),
        Degrau(
            "subir criativos novos no ângulo do melhor anúncio",
            "subir 2 criativos novos no ângulo do anúncio que mais traz resultado na conta. "
            "Me manda as peças que eu subo pausadas.",
            3,
        ),
        Degrau(
            "revisar público e verba do conjunto",
            "revisar público e verba do conjunto: se o público ficou pequeno ou a verba "
            "subiu muito nos últimos dias, voltar ao que funcionava. Me pede o histórico "
            "de alterações que eu mostro o que mudou.",
            3,
        ),
        Degrau(
            "olhar fora dos anúncios",
            "olhar fora dos anúncios: página de destino, oferta e tempo de resposta no "
            "atendimento. Quando os anúncios trazem cliques e conversas e o custo não cai, "
            "o gargalo costuma estar aí.",
            5,
        ),
    ],
    "cansando": [
        Degrau("subir criativo novo no mesmo ângulo", None, 3),
        Degrau(
            "testar um ângulo diferente",
            "testar um ângulo diferente: outra dor, outra prova (depoimento, bastidor, "
            "demonstração) ou outro formato. Me manda as peças que eu subo pausadas.",
            3,
        ),
        Degrau(
            "ampliar o público",
            "ampliar o público do conjunto para a Meta achar gente nova: tirar interesses "
            "muito fechados ou abrir a faixa de idade. Me fala o que quer mudar.",
            4,
        ),
    ],
    "reprovado": [
        Degrau("corrigir o texto ou a mídia", None, 2),
        Degrau(
            "pedir revisão à Meta",
            "pedir revisão em Qualidade da Conta, no Gerenciador de Negócios. Às vezes a "
            "Meta reprova por engano.",
            2,
        ),
        Degrau(
            "trocar por um criativo novo",
            "subir um criativo novo, sem o trecho que costuma reprovar nessa categoria. Me "
            "manda a peça que eu subo pausada.",
            3,
        ),
    ],
    "pagamento": [
        Degrau("avisar o cliente", None, 1),
        Degrau(
            "trocar a forma de pagamento",
            "ligar para o cliente e trocar a forma de pagamento em Configurações de "
            "pagamento. Cartão recusado costuma voltar a recusar.",
            1,
        ),
    ],
    "saldo": [
        Degrau("avisar o cliente para recarregar", None, 1),
        Degrau(
            "recarregar com o cliente na linha",
            "ligar para o cliente e recarregar junto, ou trocar para cartão, que não para "
            "por falta de saldo.",
            1,
        ),
    ],
    "limite": [
        Degrau("aumentar o limite de gasto", None, 1),
        Degrau(
            "zerar o limite de gasto",
            "zerar o limite de gasto da conta em Configurações de pagamento, se o cliente "
            "concordar, para a conta não parar de novo.",
            1,
        ),
    ],
    "conta_parada": [
        Degrau("pedir revisão da conta", None, 2),
        Degrau(
            "acionar o suporte da Meta",
            "abrir chamado no suporte da Meta pelo Gerenciador de Negócios e, se o cliente "
            "tiver outra conta de anúncio, preparar a migração das campanhas.",
            3,
        ),
    ],
    "parou": [
        Degrau("conferir reprovação, limite e cartão", None, 1),
        Degrau(
            "duplicar o conjunto",
            "duplicar o conjunto. Quando a entrega trava sem motivo aparente, um conjunto "
            "novo igual costuma destravar.",
            2,
        ),
    ],
    "pixel": [
        Degrau("testar o pixel", None, 2),
        Degrau(
            "revisar a instalação no site",
            "revisar a instalação do pixel com quem cuida do site: se o site mudou de "
            "versão ou de tema, o pixel costuma sair junto.",
            2,
        ),
    ],
}

PROBLEMA = {
    "custo_alto": "o custo alto", "cansando": "os anúncios cansando",
    "reprovado": "o anúncio reprovado", "pagamento": "o problema de pagamento",
    "saldo": "o saldo acabando", "limite": "o limite de gasto", "conta_parada": "a conta bloqueada",
    "parou": "a entrega parada", "pixel": "a queda do pixel",
}  # fmt: skip

CRITERIO = {
    "custo_alto": "o custo voltou ao normal", "cansando": "os anúncios voltaram a render",
    "reprovado": "o anúncio foi aprovado", "pagamento": "o pagamento foi regularizado",
    "saldo": "a conta foi recarregada", "limite": "o limite foi ajustado",
    "conta_parada": "a conta voltou", "parou": "a entrega voltou",
    "pixel": "os eventos do pixel voltaram",
}  # fmt: skip

# Problemas da conta inteira: o mesmo problema pode voltar apontando outro anúncio.
DA_CONTA = {"custo_alto", "pagamento", "saldo", "limite", "conta_parada", "pixel"}

_BOTAO = re.compile(r"^acomp:(fazer|outra|sim|nao):([0-9a-f-]{36})$")


def tem_escada(tipo: str) -> bool:
    return tipo in ESCADAS


def _dia(d: date) -> str:
    return d.strftime("%d/%m")


def _bate(a: Acompanhamento, item: Item) -> bool:
    """O item detectado hoje é o mesmo problema do acompanhamento?"""
    if item.conta_id != str(a.conta_id) or item.tipo != a.tipo:
        return False
    if a.tipo in DA_CONTA:
        return True
    if a.tipo == "cansando":
        return bool(set(item.objetos) & set(a.objetos))
    return item.chave == a.chave


async def em_curso(session: AsyncSession, usuario: Usuario, hoje: date) -> list[Acompanhamento]:
    linhas = await session.scalars(
        select(Acompanhamento).where(
            Acompanhamento.organizacao_id == usuario.organizacao_id,
            Acompanhamento.usuario_id == usuario.id,
            Acompanhamento.status.in_(("aberto", "proposto")),
        )
    )
    limite = hoje - timedelta(days=DIAS_PROPOSTO)
    return [a for a in linhas
            if a.status == "aberto" or a.criado_em.date() >= limite]  # fmt: skip


def _botoes(a_id: uuid.UUID | str, *, outra: bool) -> list[list[str]]:
    b = [[f"acomp:fazer:{a_id}", "Vou resolver"]]
    if outra:
        b.append([f"acomp:outra:{a_id}", "Outra opção"])
    return b


def _metrica(a: Acompanhamento, dados: DadosConta) -> str:
    if a.tipo != "custo_alto" or not (a.contexto.get("base") or {}).get("cpa"):
        return ""
    antes = Decimal(a.contexto["base"]["cpa"])
    agora, gasto = custo_recente(dados)
    nome = rotulo(dados.evento_conversao)
    if agora is None:
        return (f" O custo por {nome} estava em {reais(antes)}; nos últimos 3 dias foram "
                f"{reais(gasto)} sem nenhum resultado.")  # fmt: skip
    return f" O custo por {nome} foi de {reais(antes)} para {reais(agora)} nos últimos 3 dias."


def retorno(a: Acompanhamento, itens: list[Item], dados: DadosConta, hoje: date) -> Item:
    """O item do resumo com o resultado do que foi combinado, e o que muda no registro."""
    conta = a.contexto.get("conta_nome", "")
    em = next((h["em"] for h in reversed(a.historico or [])
               if h.get("evento", "").startswith("combinado")), None)  # fmt: skip
    quando = _dia(date.fromisoformat(em)) if em else "dias atrás"
    combinado = a.contexto.get("solucao", "")
    cabeca = f"*{conta}*: retorno do que combinamos em {quando} ({combinado})."
    base = {"chave": f"retorno:{a.id}", "tipo": "retorno", "conta_id": str(a.conta_id),
                "conta_nome": conta, "em_jogo": PRIORIDADE_RETORNO}  # fmt: skip
    if a.tipo == "livre":
        texto = (f"*{conta}*: em {quando} combinamos {combinado} para resolver "
                 f"{a.contexto.get('problema', 'o ponto que você trouxe')}. Resolveu?")  # fmt: skip
        return Item(texto=texto, botoes=[[f"acomp:sim:{a.id}", "Resolveu"],
                                         [f"acomp:nao:{a.id}", "Não resolveu"]],
                    acomp={"id": str(a.id), "status": "aberto", "passo": a.passo,
                           "reavaliar_em": None}, **base)  # fmt: skip
    metrica = _metrica(a, dados)
    if not any(_bate(a, i) for i in itens):
        return Item(texto=f"{cabeca}{metrica} Resolvido, encerrei esse ponto.",
                    acomp={"id": str(a.id), "status": "resolvido", "passo": a.passo,
                           "reavaliar_em": None}, **base)  # fmt: skip
    escada = ESCADAS.get(a.tipo, [])
    proximo = a.passo + 1
    if proximo >= len(escada):
        texto = (f"{cabeca}{metrica} Não resolveu, e já tentamos os caminhos que eu tinha para "
                 f"{PROBLEMA.get(a.tipo, 'esse ponto')} pelos anúncios. O que falta está fora "
                 "deles: vale conversar com o cliente sobre página, oferta e atendimento. "
                 "Encerrei o acompanhamento.")  # fmt: skip
        return Item(texto=texto, acomp={"id": str(a.id), "status": "esgotado", "passo": a.passo,
                                        "reavaliar_em": None}, **base)  # fmt: skip
    texto = f"{cabeca}{metrica} Não resolveu. Próximo passo: {escada[proximo].texto}"
    return Item(texto=texto, botoes=_botoes(a.id, outra=proximo + 1 < len(escada)),
                acomp={"id": str(a.id), "status": "proposto", "passo": proximo,
                       "reavaliar_em": None}, **base)  # fmt: skip


def separar(acomps: list[Acompanhamento], conta_id: str, itens: list[Item], dados: DadosConta,
            hoje: date) -> tuple[list[Item], list[Item]]:  # fmt: skip
    """Tira os alertas que já estão em acompanhamento e monta os retornos que venceram."""
    da_conta = [a for a in acomps if str(a.conta_id) == conta_id]
    retornos = [retorno(a, itens, dados, hoje) for a in da_conta
                if a.status == "aberto" and a.reavaliar_em and a.reavaliar_em <= hoje]  # fmt: skip
    livres = [i for i in itens if not any(_bate(a, i) for a in da_conta)]
    return livres, retornos


async def aplicar(session: AsyncSession, usuario: Usuario, itens: list[Item], hoje: date) -> None:
    """Grava o que os retornos enviados mudaram."""
    for item in itens:
        if not item.acomp:
            continue
        a = await session.get(Acompanhamento, uuid.UUID(item.acomp["id"]))
        if a is None or a.usuario_id != usuario.id:
            continue
        a.status, a.passo = item.acomp["status"], item.acomp["passo"]
        a.reavaliar_em = None
        a.historico = [*a.historico, {"em": hoje.isoformat(), "evento": f"retorno:{a.status}"}]
        if a.status == "proposto":  # o próximo degrau só vale quando o gestor escolher
            a.contexto = {**a.contexto, "solucao": ESCADAS[a.tipo][a.passo].rotulo}


async def _do_item(session: AsyncSession, usuario: Usuario, item: dict[str, Any]) -> Acompanhamento:
    """O acompanhamento em curso desse problema, ou um novo (proposto, no degrau 0)."""
    linhas = await session.scalars(
        select(Acompanhamento).where(
            Acompanhamento.organizacao_id == usuario.organizacao_id,
            Acompanhamento.usuario_id == usuario.id,
            Acompanhamento.chave == item["chave"],
            Acompanhamento.status.in_(("aberto", "proposto")),
        )
    )
    a = linhas.first()
    if a is None:
        a = Acompanhamento(
            organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
            conta_id=uuid.UUID(item["conta_id"]), chave=item["chave"], tipo=item["tipo"],
            status="proposto", passo=0, objetos=list(item.get("objetos") or []),
            contexto={"conta_nome": item["conta_nome"], "base": item.get("base"),
                      "solucao": ESCADAS[item["tipo"]][0].rotulo},
            historico=[],
        )  # fmt: skip
        session.add(a)
        await session.flush()
    return a


def _combinar(a: Acompanhamento, hoje: date) -> str:
    degrau = ESCADAS[a.tipo][a.passo]
    a.status, a.reavaliar_em = "aberto", hoje + timedelta(days=degrau.prazo)
    a.contexto = {**a.contexto, "solucao": degrau.rotulo}
    a.historico = [*a.historico, {"em": hoje.isoformat(), "evento": f"combinado:{a.passo}"}]
    return (f"Combinado. No dia {_dia(a.reavaliar_em)} eu confiro se "
            f"{CRITERIO.get(a.tipo, 'resolveu')} e te conto no resumo da manhã.")  # fmt: skip


async def combinar_item(session: AsyncSession, usuario: Usuario, item: dict[str, Any],
                        hoje: date) -> str:  # fmt: skip
    """O gestor vai fazer a solução do item (degrau 0)."""
    a = await _do_item(session, usuario, item)
    return _combinar(a, hoje)


def _opcao(a: Acompanhamento) -> Saida:
    escada = ESCADAS[a.tipo]
    conta = a.contexto.get("conta_nome", "")
    texto = f"Outra opção para {PROBLEMA.get(a.tipo, 'esse ponto')} na *{conta}*: {escada[a.passo].texto}"
    b = _botoes(a.id, outra=a.passo + 1 < len(escada))
    return Saida([texto], botoes=[Botao(i, t) for i, t in b])


def _sem_mais(a: Acompanhamento, hoje: date) -> Saida:
    a.status = "esgotado"
    a.historico = [*a.historico, {"em": hoje.isoformat(), "evento": "esgotado"}]
    return Saida([(f"Essas eram as opções que eu tenho para {PROBLEMA.get(a.tipo, 'esse ponto')} "
                   "pelos anúncios. Se nenhuma serve, o caminho está fora deles: página, oferta "
                   "e atendimento. Me conta o que você está vendo que eu penso junto.")])  # fmt: skip


async def outra_do_item(session: AsyncSession, usuario: Usuario, item: dict[str, Any],
                        hoje: date) -> Saida:  # fmt: skip
    a = await _do_item(session, usuario, item)
    return _avancar(a, hoje)


def _avancar(a: Acompanhamento, hoje: date) -> Saida:
    if a.passo + 1 >= len(ESCADAS.get(a.tipo, [])):
        return _sem_mais(a, hoje)
    a.passo += 1
    a.status, a.reavaliar_em = "proposto", None
    a.historico = [*a.historico, {"em": hoje.isoformat(), "evento": f"outra:{a.passo}"}]
    return _opcao(a)


def eh_botao(texto: str) -> bool:
    return bool(_BOTAO.match(texto or ""))


async def responder(session: AsyncSession, usuario: Usuario, texto: str, hoje: date) -> Saida:
    m = _BOTAO.match(texto)
    acao = m.group(1)
    a = await session.get(Acompanhamento, uuid.UUID(m.group(2)))
    if a is None or a.usuario_id != usuario.id or a.status not in ("aberto", "proposto"):
        return Saida(["Esse ponto já foi encerrado. Se ele voltou, eu aviso no resumo da manhã."])
    if acao == "sim":
        a.status = "resolvido"
        a.historico = [*a.historico, {"em": hoje.isoformat(), "evento": "resolvido"}]
        return Saida(["Ótimo, encerrei esse ponto."])
    if acao == "nao":
        a.status = "nao_resolvido"
        a.historico = [*a.historico, {"em": hoje.isoformat(), "evento": "nao_resolvido"}]
        return Saida([("Entendi. Me conta o que você viu na conta desde então que eu proponho "
                       "outro caminho.")])  # fmt: skip
    if acao == "fazer":
        return Saida([_combinar(a, hoje)])
    return _avancar(a, hoje)


# --- combinados da conversa (copiloto) ---


async def combinar_livre(session: AsyncSession, usuario: Usuario, conta: ContaAnuncio,
                         problema: str, solucao: str, dias: int, hoje: date) -> Acompanhamento:  # fmt: skip
    dias = max(1, min(int(dias or 3), 14))
    a = Acompanhamento(
        organizacao_id=usuario.organizacao_id, usuario_id=usuario.id, conta_id=conta.id,
        chave=f"livre:{conta.id}:{hoje.isoformat()}:{problema[:80]}", tipo="livre",
        status="aberto", passo=0, reavaliar_em=hoje + timedelta(days=dias), objetos=[],
        contexto={"conta_nome": conta.nome, "problema": problema[:300], "solucao": solucao[:300]},
        historico=[{"em": hoje.isoformat(), "evento": "combinado:0"}],
    )  # fmt: skip
    session.add(a)
    await session.flush()
    return a


async def para_o_copiloto(session: AsyncSession, conta: ContaAnuncio, hoje: date) -> str:
    """O que está combinado e o que já foi tentado nessa conta, para a conversa."""
    linhas = (await session.scalars(
        select(Acompanhamento).where(
            Acompanhamento.organizacao_id == conta.organizacao_id,
            Acompanhamento.conta_id == conta.id,
            Acompanhamento.criado_em >= hoje - timedelta(days=45),
        ).order_by(Acompanhamento.criado_em.desc()).limit(8)
    )).all()  # fmt: skip
    if not linhas:
        return ""
    saida = ["ACOMPANHAMENTOS (problema, o que foi combinado, situação)"]
    for a in linhas:
        problema = a.contexto.get("problema") or PROBLEMA.get(a.tipo, a.tipo)
        tentados = ""
        if a.tipo in ESCADAS:
            feitos = [ESCADAS[a.tipo][p].rotulo for p in range(a.passo + 1)]
            tentados = f"; caminhos já propostos: {', '.join(feitos)}"
        quando = f", conferir em {_dia(a.reavaliar_em)}" if a.reavaliar_em else ""
        saida.append(
            f"- {problema}: {a.contexto.get('solucao', '')} [{a.status}{quando}]{tentados}"
        )
    return "\n".join(saida)
