"""Resumo da semana do time, para o dono da agência e os coordenadores (segunda às 8h).

Só vai para espaços com time (alguém além do dono). Três mensagens no máximo:
1. panorama: contas ativas, investimento contra a semana anterior e quantas contas
   melhoraram ou pioraram o custo por resultado (custo não se soma entre contas:
   consulta e venda não se misturam);
2. o time, gestor por gestor: contas, pontos que o resumo da manhã apontou, quantos foram
   resolvidos (ação pela IA ou "já estou vendo"), quantos ficaram 3 dias ou mais sem
   resposta e em quantos dias da semana ele usou a IA;
3. onde olhar: até 3 contas que mais pioraram ou com ponto parado, com o gestor.
"""

import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.leitura_decisao import montar_dados
from agente_trafego.db.models import (
    AcaoExecutada,
    AcessoConta,
    Acompanhamento,
    ContaAnuncio,
    DirecaoMensagem,
    MensagemWhatsApp,
    Papel,
    ResumoDiario,
    ResumoSemanal,
    StatusAcao,
    StatusUsuario,
    Usuario,
)
from agente_trafego.db.models.conta import StatusConta
from agente_trafego.db.repositorios import registrar_mensagem
from agente_trafego.decisao.metricas import Totais, agregar
from agente_trafego.grafos.comando.estado import Saida
from agente_trafego.grafos.comando.numeros import reais
from agente_trafego.resumo.envio import FUSO, JANELA_WHATSAPP, dia_local

log = logging.getLogger(__name__)

MODELO = "resumo_da_semana"
VER = "semana:ver"
SUPERVISAO = {Papel.ADMIN, Papel.COORDENADOR}
RESULTADOS_MINIMOS = 5  # por semana, para comparar custo por resultado
VARIACAO = Decimal("0.10")  # 10% para dizer que melhorou ou piorou
DIAS_PARADO = 3
NOME_PONTO = {
    "custo_alto": "custo por resultado acima do normal",
    "parou": "campanha ou conjunto que parou de entregar",
    "reprovado": "anúncio reprovado",
    "pixel": "queda nos eventos do pixel",
    "cansando": "anúncios cansando",
    "pagamento": "problema de pagamento",
    "conta_parada": "conta bloqueada",
    "saldo": "saldo pré-pago acabando",
    "limite": "limite de gasto da conta perto do fim",
    "verba_estoura": "verba do mês vai estourar",
    "verba_sobra": "verba do mês vai sobrar",
    "meta_atrasada": "meta de resultados atrasada",
}


@dataclass
class Conta:
    conta: ContaAnuncio
    atual: Totais
    anterior: Totais
    responsaveis: list[str] = field(default_factory=list)

    def cpa(self, t: Totais) -> Decimal | None:
        return t.gasto / t.conversoes if t.conversoes >= RESULTADOS_MINIMOS else None

    @property
    def variacao(self) -> Decimal | None:
        a, b = self.cpa(self.anterior), self.cpa(self.atual)
        return (b - a) / a if a and b is not None else None


@dataclass
class Gestor:
    nome: str
    contas: int = 0
    apontados: int = 0
    resolvidos: int = 0
    confirmados: int = 0  # acompanhamentos que o retorno confirmou como resolvidos
    parados: list[tuple[str, str, int]] = field(default_factory=list)  # (conta, tipo, dias)
    dias_de_uso: int = 0


def semana_de(hoje: date) -> tuple[date, date]:
    """A semana fechada mais recente: de segunda a domingo."""
    inicio = hoje - timedelta(days=hoje.weekday() + 7)
    return inicio, inicio + timedelta(days=6)


def _primeiro(nome: str | None) -> str:
    return (nome or "").split()[0] if nome else ""


def _tipo_da_chave(chave: str) -> str:
    return chave.split(":", 1)[0]


async def _contas(session: AsyncSession, org, agora, inicio: date, fim: date) -> list[Conta]:
    contas = (await session.scalars(
        select(ContaAnuncio).where(ContaAnuncio.organizacao_id == org,
                                   ContaAnuncio.status == StatusConta.ATIVA)
        .order_by(ContaAnuncio.nome)
    )).all()  # fmt: skip
    nomes = defaultdict(list)
    for conta_id, nome in await session.execute(
        select(AcessoConta.conta_id, Usuario.nome)
        .join(Usuario, (Usuario.organizacao_id == AcessoConta.organizacao_id)
              & (Usuario.id == AcessoConta.usuario_id))
        .where(AcessoConta.organizacao_id == org, Usuario.status == StatusUsuario.ATIVO,
               Usuario.papel.not_in(SUPERVISAO))
    ):  # fmt: skip
        nomes[conta_id].append(_primeiro(nome))
    saida = []
    for c in contas:
        try:
            dados, _ = await montar_dados(session, c, agora=agora)
        except Exception:
            log.exception("resumo semanal: não li a conta %s", c.id)
            continue
        atual = agregar(dados.dias, inicio, fim).get("conta", Totais())
        anterior = agregar(dados.dias, inicio - timedelta(days=7), inicio - timedelta(days=1))
        saida.append(Conta(c, atual, anterior.get("conta", Totais()), sorted(set(nomes[c.id]))))
    return saida


async def _gestor(session: AsyncSession, u: Usuario, inicio: date, fim: date) -> Gestor:
    g = Gestor(nome=u.nome, contas=len(await contas_visiveis(session, u)))
    linhas = (await session.scalars(
        select(ResumoDiario).where(ResumoDiario.organizacao_id == u.organizacao_id,
                                   ResumoDiario.usuario_id == u.id,
                                   ResumoDiario.data.between(inicio, fim))
    )).all()  # fmt: skip
    dias, nomes_conta, objetos, vistos = defaultdict(int), {}, {}, set()
    for linha in linhas:
        vistos |= set(linha.vistos or [])
        for item in linha.itens_validos():
            if item.get("tipo") == "retorno":
                continue
            dias[item["chave"]] += 1
            nomes_conta[item["chave"]] = item.get("conta_nome", "")
            objetos[item["chave"]] = set(item.get("objetos") or [])
    agido = set()
    for pedido in await session.scalars(
        select(AcaoExecutada.pedido).where(
            AcaoExecutada.organizacao_id == u.organizacao_id, AcaoExecutada.pedido_por == u.id,
            AcaoExecutada.status == StatusAcao.OK,
            AcaoExecutada.executada_em >= datetime.combine(inicio, datetime.min.time(), FUSO),
            AcaoExecutada.executada_em < datetime.combine(fim + timedelta(days=1),
                                                          datetime.min.time(), FUSO),
        )
    ):  # fmt: skip
        for chave in ("objeto", "alvo"):
            if (pedido or {}).get(chave):
                agido.add(pedido[chave]["id"])
    g.apontados = len(dias)
    for a in await session.scalars(
        select(Acompanhamento).where(Acompanhamento.organizacao_id == u.organizacao_id,
                                     Acompanhamento.usuario_id == u.id,
                                     Acompanhamento.status == "resolvido")
    ):  # fmt: skip
        fechado = next((h["em"] for h in reversed(a.historico or [])
                        if h.get("evento") in ("retorno:resolvido", "resolvido")), None)  # fmt: skip
        if fechado and inicio <= date.fromisoformat(fechado) <= fim:
            g.confirmados += 1
    resolvidos = {c for c in dias if c in vistos or objetos[c] & agido}
    g.resolvidos = len(resolvidos)
    g.parados = sorted(
        ((nomes_conta[c], _tipo_da_chave(c), n) for c, n in dias.items()
         if c not in resolvidos and n >= DIAS_PARADO),
        key=lambda x: -x[2],
    )  # fmt: skip
    datas = await session.scalars(
        select(func.date(func.timezone("America/Sao_Paulo", MensagemWhatsApp.criado_em)))
        .where(MensagemWhatsApp.organizacao_id == u.organizacao_id,
               MensagemWhatsApp.usuario_id == u.id,
               MensagemWhatsApp.direcao == DirecaoMensagem.ENTRADA)
        .distinct()
    )  # fmt: skip
    g.dias_de_uso = sum(1 for d in datas if d and inicio <= d <= fim)
    return g


def _pct(atual: Decimal, anterior: Decimal) -> str:
    if not anterior:
        return ""
    v = (atual - anterior) / anterior * 100
    return f", {'+' if v >= 0 else ''}{v:.0f}%".replace(".", ",")


def textos(
    nome: str, inicio: date, fim: date, contas: list[Conta], gestores: list[Gestor]
) -> list[str]:
    gasto = sum((c.atual.gasto for c in contas), Decimal(0))
    antes = sum((c.anterior.gasto for c in contas), Decimal(0))
    ativas = [c for c in contas if c.atual.gasto > 0]
    variacoes = [c.variacao for c in contas if c.variacao is not None]
    melhor = sum(1 for v in variacoes if v <= -VARIACAO)
    pior = sum(1 for v in variacoes if v >= VARIACAO)
    panorama = [f"Bom dia, {nome}. Resumo da semana do time ({inicio:%d/%m} a {fim:%d/%m}):",
                (f"• {len(ativas)} conta(s) com investimento na semana, somando {reais(gasto)} "
                f"(semana anterior: {reais(antes)}{_pct(gasto, antes)}).")]  # fmt: skip
    if variacoes:
        panorama.append(f"• Custo por resultado (CPA): {melhor} conta(s) melhoraram, {pior} "
                        f"pioraram e {len(variacoes) - melhor - pior} ficaram estáveis.")  # fmt: skip
    saida = ["\n".join(panorama)]

    if gestores:
        linhas = ["Por gestor:"]
        for g in sorted(gestores, key=lambda g: g.nome.lower()):
            parados = f", {len(g.parados)} parado(s) 3 dias ou mais" if g.parados else ""
            confirmados = (f" ({g.confirmados} confirmado(s) no retorno)" if g.confirmados
                           else "")  # fmt: skip
            linhas.append(f"• {_primeiro(g.nome)}: {g.contas} conta(s), {g.apontados} ponto(s) "
                          f"apontado(s), {g.resolvidos} resolvido(s){confirmados}{parados}. "
                          "Usou a IA em "
                          f"{g.dias_de_uso} dia(s).")  # fmt: skip
        saida.append("\n".join(linhas))

    olhar = []
    piores = sorted((c for c in contas if c.variacao is not None and c.variacao >= VARIACAO),
                    key=lambda c: -c.atual.gasto)  # fmt: skip
    for c in piores[:3]:
        quem = f" ({', '.join(c.responsaveis)})" if c.responsaveis else ""
        olhar.append(f"• *{c.conta.nome}*{quem}: custo por resultado de "
                     f"{reais(c.cpa(c.anterior))} para {reais(c.cpa(c.atual))}, com "
                     f"{reais(c.atual.gasto)} investidos.")  # fmt: skip
    for g in gestores:
        for conta, tipo, dias in g.parados:
            if len(olhar) >= 3:
                break
            olhar.append(f"• *{conta}* ({_primeiro(g.nome)}): {NOME_PONTO.get(tipo, 'ponto')} "
                         f"apareceu em {dias} resumos seguidos sem resposta.")  # fmt: skip
    if olhar:
        saida.append("\n".join(["Onde olhar:", *olhar[:3]]))
    return saida


async def montar(session: AsyncSession, destino: Usuario, agora: datetime) -> list[str] | None:
    """As mensagens do resumo para o dono ou coordenador; None se não há time."""
    org = destino.organizacao_id
    time = (await session.scalars(
        select(Usuario).where(Usuario.organizacao_id == org, Usuario.status == StatusUsuario.ATIVO,
                              Usuario.id != destino.id)
    )).all()  # fmt: skip
    if not time:
        return None
    inicio, fim = semana_de(dia_local(agora))
    contas = await _contas(session, org, agora, inicio, fim)
    gestores = [await _gestor(session, u, inicio, fim) for u in time
                if u.papel in (Papel.GESTOR, Papel.ASSISTENTE)]  # fmt: skip
    return textos(_primeiro(destino.nome) or "Oi", inicio, fim, contas, gestores)


@dataclass
class ResultadoSemanal:
    enviados: list[str] = field(default_factory=list)
    modelos: list[str] = field(default_factory=list)
    falhas: list[str] = field(default_factory=list)


async def _ultima_entrada(session, u: Usuario) -> datetime | None:
    return await session.scalar(
        select(func.max(MensagemWhatsApp.criado_em)).where(
            MensagemWhatsApp.organizacao_id == u.organizacao_id,
            MensagemWhatsApp.usuario_id == u.id,
            MensagemWhatsApp.direcao == DirecaoMensagem.ENTRADA,
        )
    )


async def _registrar(session, u: Usuario, ids: list[str], texto: str) -> None:
    for wa_id in ids:
        await registrar_mensagem(session, organizacao_id=u.organizacao_id, usuario_id=u.id,
                                 wa_message_id=wa_id, direcao=DirecaoMensagem.SAIDA,
                                 tipo="text", conteudo=texto)  # fmt: skip


async def enviar_semanais(session: AsyncSession, whatsapp, agora: datetime) -> ResultadoSemanal:
    r = ResultadoSemanal()
    inicio, _ = semana_de(dia_local(agora))
    destinos = (await session.scalars(
        select(Usuario).where(Usuario.status == StatusUsuario.ATIVO,
                              Usuario.papel.in_(SUPERVISAO),
                              Usuario.telefone_whatsapp.is_not(None))
    )).all()  # fmt: skip
    for u in destinos:
        ja = await session.scalar(select(ResumoSemanal.id).where(
            ResumoSemanal.usuario_id == u.id, ResumoSemanal.semana == inicio))  # fmt: skip
        if ja is not None:
            continue
        try:
            partes = await montar(session, u, agora)
            if not partes:
                continue
            linha = ResumoSemanal(organizacao_id=u.organizacao_id, usuario_id=u.id,
                                  semana=inicio, status="enviado", textos=partes, enviado_em=agora)  # fmt: skip
            session.add(linha)
            ultima = await _ultima_entrada(session, u)
            if ultima is not None and agora - ultima < JANELA_WHATSAPP:
                for texto in partes:
                    await _registrar(
                        session, u, await whatsapp.enviar_texto(u.telefone_whatsapp, texto), texto
                    )
                r.enviados.append(str(u.id))
            else:
                ids = await whatsapp.enviar_modelo(
                    u.telefone_whatsapp, MODELO,
                    [_primeiro(u.nome) or "Oi", "como foi a semana de cada gestor"],
                    botao_resposta=VER,
                )  # fmt: skip
                await _registrar(session, u, ids, f"[modelo {MODELO}]")
                linha.status = "aguardando_ver"
                r.modelos.append(str(u.id))
            await session.commit()
        except Exception:
            await session.rollback()
            log.exception("resumo semanal falhou (usuario=%s)", u.id)
            r.falhas.append(str(u.id))
    return r


_BOTAO = re.compile(r"^semana:ver$")


def eh_botao(texto: str) -> bool:
    return bool(_BOTAO.match(texto.strip()))


async def responder(session: AsyncSession, usuario: Usuario, agora: datetime) -> Saida:
    linha = await session.scalar(
        select(ResumoSemanal).where(
            ResumoSemanal.organizacao_id == usuario.organizacao_id,
            ResumoSemanal.usuario_id == usuario.id,
            ResumoSemanal.semana >= dia_local(agora) - timedelta(days=14),
        ).order_by(ResumoSemanal.semana.desc()).limit(1)
    )  # fmt: skip
    if linha is None or not linha.textos:
        return Saida([("Esse resumo já passou. Na segunda chega o próximo; se quiser, me "
                      "pergunta agora como estão as contas do time.")])  # fmt: skip
    linha.status = "visto"
    return Saida(list(linha.textos))
