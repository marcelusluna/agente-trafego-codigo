"""Time da agência: o dono convida o gestor pelo WhatsApp e o gestor aceita.

Todo número novo ganha um espaço próprio (onboarding.py). Para o dono acompanhar o
time, o gestor precisa entrar no espaço da agência, e isso só acontece com o aceite
dele: as contas vêm do Facebook pessoal do gestor.

Ao aceitar, o gestor ganha um perfil no espaço da agência com o mesmo número, a conexão
do Facebook é refeita lá (a Meta confere o acesso de novo), o que ele ensinou sobre cada
conta e a verba do mês vão junto, e o espaço antigo fica inativo. Conta que o dono já
enxergava não duplica: é a mesma conta no espaço da agência.
"""

import logging
import re
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego import telefone as tel
from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.conversa import obter_conversa
from agente_trafego.db.models import (
    Conexao,
    ContaAnuncio,
    ConviteTime,
    DirecaoMensagem,
    FatoCliente,
    MensagemWhatsApp,
    MetricaDiaria,
    ObjetoAnuncio,
    OpiniaoGestor,
    Organizacao,
    Papel,
    Plataforma,
    StatusConexao,
    StatusConta,
    StatusOrganizacao,
    StatusUsuario,
    Usuario,
    VendaInformada,
)
from agente_trafego.grafos.comando.estado import Botao, Saida
from agente_trafego.integracoes.coleta import coletar_conta
from agente_trafego.integracoes.meta.cliente import ErroMeta
from agente_trafego.integracoes.meta.conexao import conectar_meta, contexto_cripto

log = logging.getLogger(__name__)

VALIDADE = timedelta(days=7)
JANELA_WHATSAPP = timedelta(hours=24)
MODELO = "convite_time"
SUPERVISAO = {Papel.ADMIN, Papel.COORDENADOR}
DIAS_COLETA = 30
MAX_COLETAS = 3

_PEDIDO = re.compile(
    r"\b(adiciona|adicione|adicionar|convida|convide|convidar|coloca|coloque|colocar|"
    r"inclui|inclua|incluir|bota|bote|chama|chame)\b",
    re.IGNORECASE,
)
_TIME = re.compile(r"\b(time|equipe)\b", re.IGNORECASE)
_NUMERO = re.compile(r"\+?\d[\d\s().-]{8,}\d")
_NOME = re.compile(
    r"\b(?:adiciona|adicione|adicionar|convida|convide|convidar|coloca|coloque|colocar|"
    r"inclui|inclua|incluir|bota|bote|chama|chame)\s+(?:o|a)?\s*([A-ZÀ-Úa-zà-ú][\wÀ-ú]*"
    r"(?:\s+[A-ZÀ-Ú][\wÀ-ú]*)?)",
    re.IGNORECASE,
)
_PALAVRAS_SEM_NOME = {"no", "na", "pro", "pra", "para", "ao", "meu", "minha", "um", "uma",
                      "esse", "este", "time", "equipe", "gestor", "gestora"}  # fmt: skip
_BOTAO = re.compile(r"^time:(ver|aceitar|recusar):([0-9a-f-]{36})$")


def pedido_de_convite(texto: str) -> tuple[str, str | None] | None:
    """(telefone, nome) quando a mensagem pede para pôr alguém no time."""
    if not (_PEDIDO.search(texto) and _TIME.search(texto)):
        return None
    m = _NUMERO.search(texto)
    if not m:
        return None
    numero = tel.normalizar(m.group(0))
    if len(numero) in (10, 11):  # número brasileiro sem o 55
        numero = "55" + numero
    if not 12 <= len(numero) <= 15:
        return None
    nome = None
    n = _NOME.search(texto)
    if n:
        palavras = [p for p in n.group(1).split() if p.lower() not in _PALAVRAS_SEM_NOME]
        nome = " ".join(palavras).strip().title() or None
    return numero, nome


def eh_botao(texto: str) -> bool:
    return bool(_BOTAO.match(texto.strip()))


def _primeiro(nome: str | None) -> str:
    return (nome or "").split()[0] if nome else ""


def _final(numero: str) -> str:
    return f"final {numero[-4:]}"


async def _ultima_entrada(session: AsyncSession, u: Usuario) -> datetime | None:
    return await session.scalar(
        select(func.max(MensagemWhatsApp.criado_em)).where(
            MensagemWhatsApp.organizacao_id == u.organizacao_id,
            MensagemWhatsApp.usuario_id == u.id,
            MensagemWhatsApp.direcao == DirecaoMensagem.ENTRADA,
        )
    )


async def _usuario_do_numero(session: AsyncSession, numero: str) -> Usuario | None:
    return await session.scalar(
        select(Usuario).where(
            Usuario.telefone_whatsapp.in_(tel.variantes(numero)),
            Usuario.status == StatusUsuario.ATIVO,
        )
    )


def texto_convite(dono: Usuario) -> str:
    nome = _primeiro(dono.nome) or "O dono da agência"
    return (f"{nome} quer te adicionar ao time dele no copiloto de tráfego. Se aceitar, "
            f"{nome} passa a acompanhar as contas que o seu Facebook enxerga e como foi a "
            "sua semana. Para você nada muda no dia a dia, e o que você já me ensinou vai "
            "junto.")  # fmt: skip


def botoes(convite: ConviteTime) -> list[Botao]:
    return [Botao(f"time:aceitar:{convite.id}", "Aceitar"),
            Botao(f"time:recusar:{convite.id}", "Recusar")]  # fmt: skip


async def convidar(
    session: AsyncSession, dono: Usuario, numero: str, nome: str | None, agora: datetime,
    whatsapp,
) -> Saida:  # fmt: skip
    if dono.papel not in SUPERVISAO:
        return Saida(["Quem adiciona gente ao time é o dono da agência ou um coordenador."])
    if tel.normalizar(dono.telefone_whatsapp or "") in tel.variantes(numero):
        return Saida(["Esse é o seu próprio número."])
    convidado = await _usuario_do_numero(session, numero)
    rotulo = nome or (convidado.nome if convidado else None) or f"o número de {_final(numero)}"
    if convidado is not None and convidado.organizacao_id == dono.organizacao_id:
        return Saida([f"{rotulo} já está no seu time."])
    convite = await session.scalar(
        select(ConviteTime).where(
            ConviteTime.organizacao_id == dono.organizacao_id,
            ConviteTime.telefone == numero,
            ConviteTime.status == "pendente",
        )
    )
    if convite is None:
        convite = ConviteTime(organizacao_id=dono.organizacao_id, convidado_por_id=dono.id,
                              telefone=numero, status="pendente")  # fmt: skip
        session.add(convite)
    convite.nome, convite.expira_em, convite.mostrado_em = nome, agora + VALIDADE, None
    await session.flush()

    entregue = False
    ultima = await _ultima_entrada(session, convidado) if convidado else None
    try:
        if ultima is not None and agora - ultima < JANELA_WHATSAPP:
            await whatsapp.enviar_botoes(numero, texto_convite(dono),
                                         [(b.id, b.titulo) for b in botoes(convite)])  # fmt: skip
            convite.mostrado_em = agora
            entregue = True
        else:
            await whatsapp.enviar_modelo(numero, MODELO, [_primeiro(dono.nome) or "Sua agência"],
                                         botao_resposta=f"time:ver:{convite.id}")  # fmt: skip
            entregue = True
    except Exception:
        log.warning("convite não entregue agora (final %s)", numero[-4:], exc_info=True)
    if entregue:
        return Saida([(f"Mandei o convite para {rotulo}. Quando aceitar, entra no seu time e "
                      "eu te aviso.")])  # fmt: skip
    return Saida([(f"O convite para {rotulo} está pronto, mas só consigo mostrar quando ele "
                  "mandar uma mensagem para este número. Pede para ele mandar um oi aqui que "
                  "o convite aparece na hora.")])  # fmt: skip


async def convite_pendente(
    session: AsyncSession, usuario: Usuario, agora: datetime
) -> ConviteTime | None:
    if not usuario.telefone_whatsapp:
        return None
    return await session.scalar(
        select(ConviteTime)
        .where(
            ConviteTime.telefone.in_(tel.variantes(usuario.telefone_whatsapp)),
            ConviteTime.status == "pendente",
            ConviteTime.expira_em > agora,
            ConviteTime.organizacao_id != usuario.organizacao_id,
        )
        .order_by(ConviteTime.criado_em.desc())
        .limit(1)
    )


async def mostrar(session: AsyncSession, convite: ConviteTime, agora: datetime) -> Saida:
    dono = await session.get(Usuario, convite.convidado_por_id)
    convite.mostrado_em = agora
    return Saida([texto_convite(dono)], botoes(convite))


async def anexar_convite(session: AsyncSession, usuario: Usuario, saida: Saida, agora) -> Saida:
    """Convite que ainda não foi visto entra depois da resposta, com os botões dele.

    Fica para a próxima mensagem se a resposta já tem 3 mensagens."""
    convite = await convite_pendente(session, usuario, agora)
    if convite is None or convite.mostrado_em is not None or len(saida.textos) >= 3:
        return saida
    extra = await mostrar(session, convite, agora)
    por_texto = saida.botoes_por_texto or [[] for _ in saida.textos]
    if not saida.botoes_por_texto and saida.botoes:
        por_texto[-1] = saida.botoes
    if saida.link is not None:  # o botão de link vai na última mensagem: não dá para emendar
        convite.mostrado_em = None
        return saida
    return Saida([*saida.textos, *extra.textos], botoes_por_texto=[*por_texto, extra.botoes])


async def responder_botao(
    session: AsyncSession, usuario: Usuario, texto: str, *, agora: datetime, ctx
) -> Saida:
    acao, convite_id = _BOTAO.match(texto.strip()).groups()
    convite = await session.get(ConviteTime, uuid.UUID(convite_id))
    numero = tel.normalizar(usuario.telefone_whatsapp or "")
    if (convite is None or convite.telefone not in tel.variantes(numero)
            or convite.status != "pendente" or convite.expira_em <= agora):  # fmt: skip
        return Saida([("Esse convite não vale mais. Se ainda fizer sentido, pede para quem "
                      "convidou mandar outro.")])  # fmt: skip
    if acao == "ver":
        return await mostrar(session, convite, agora)
    dono = await session.get(Usuario, convite.convidado_por_id)
    convite.respondido_em = agora
    if acao == "recusar":
        convite.status = "recusado"
        await _avisar(session, ctx, dono, agora,
                      f"{usuario.nome} recusou o convite para o time.")  # fmt: skip
        return Saida(["Combinado, você continua com o seu espaço como está."])
    return await juntar(session, usuario, convite, dono, agora=agora, ctx=ctx)


async def _avisar(session, ctx, destino: Usuario | None, agora: datetime, texto: str) -> None:
    """Aviso ao dono, só dentro da janela de 24 horas (fora dela, o resumo semanal conta)."""
    if destino is None or not destino.telefone_whatsapp or ctx is None or ctx.whatsapp is None:
        return
    ultima = await _ultima_entrada(session, destino)
    if ultima is None or agora - ultima >= JANELA_WHATSAPP:
        return
    try:
        await ctx.whatsapp.enviar_texto(destino.telefone_whatsapp, texto)
    except Exception:
        log.warning("aviso ao dono não enviado", exc_info=True)


async def juntar(
    session: AsyncSession, usuario: Usuario, convite: ConviteTime, dono: Usuario | None, *,
    agora: datetime, ctx,
) -> Saida:  # fmt: skip
    """Leva o gestor para o espaço da agência (ver docstring do módulo)."""
    from agente_trafego.integracoes.meta.cliente import get_fabrica_meta
    from agente_trafego.seguranca.cripto import get_cifrador

    cifrador = getattr(ctx, "cifrador", None) or get_cifrador()
    fabrica = getattr(ctx, "fabrica", None) or get_fabrica_meta()
    antiga_org = usuario.organizacao_id
    outros = await session.scalar(
        select(func.count()).select_from(Usuario).where(
            Usuario.organizacao_id == antiga_org, Usuario.id != usuario.id,
            Usuario.status == StatusUsuario.ATIVO,
        )
    )  # fmt: skip
    if outros:
        return Saida([("Você já tem um time no seu espaço, então não consigo te mover sozinho "
                      "sem desfazer o time. Fala com a Luna que a gente resolve junto.")])  # fmt: skip

    # token do Facebook, decifrado no contexto do espaço antigo
    token = None
    conexao = await session.scalar(
        select(Conexao).where(
            Conexao.organizacao_id == antiga_org, Conexao.usuario_id == usuario.id,
            Conexao.plataforma == Plataforma.META, Conexao.status == StatusConexao.ATIVA,
        )
    )  # fmt: skip
    if conexao is not None:
        try:
            token = await cifrador.decifrar(conexao.token_criptografado,
                                            contexto_cripto(antiga_org, Plataforma.META))  # fmt: skip
        except Exception:
            log.warning("não decifrou o token ao entrar no time", exc_info=True)
    contas_antigas = list(await session.scalars(
        select(ContaAnuncio).where(ContaAnuncio.organizacao_id == antiga_org)
    ))  # fmt: skip
    conversa_antiga = await obter_conversa(session, usuario)

    numero = usuario.telefone_whatsapp
    usuario.telefone_whatsapp = None
    usuario.status = StatusUsuario.INATIVO
    if conexao is not None:
        conexao.status = StatusConexao.DESCONECTADA
    org_antiga = await session.get(Organizacao, antiga_org)
    if org_antiga is not None:
        org_antiga.status = StatusOrganizacao.CANCELADO
    await session.flush()

    novo = Usuario(organizacao_id=convite.organizacao_id, nome=usuario.nome, papel=Papel.GESTOR,
                   telefone_whatsapp=numero, email=usuario.email,
                   resumo_ativo=usuario.resumo_ativo, resumo_hora=usuario.resumo_hora)  # fmt: skip
    session.add(novo)
    convite.status = "aceito"
    await session.flush()
    nova_conversa = await obter_conversa(session, novo)
    nova_conversa.modo = conversa_antiga.modo

    conectou = False
    if token:
        try:
            await conectar_meta(session, usuario=novo, token=token, cifrador=cifrador,
                                fabrica_meta=fabrica)  # fmt: skip
            conectou = True
        except ErroMeta:
            log.warning("token não valeu ao entrar no time", exc_info=True)
    levados = await _levar_memoria(session, contas_antigas, usuario, novo)
    if conectou:
        await _coletar_sem_dados(session, novo, fabrica, token, agora)

    nome_dono = _primeiro(dono.nome) if dono else "o dono da agência"
    await _avisar(session, ctx, dono, agora, f"{novo.nome} aceitou e entrou no seu time.")
    texto = f"Pronto, você entrou no time de {nome_dono}."
    if conectou:
        n = len(await contas_visiveis(session, novo))
        texto += f" Suas {n} conta(s) vieram junto"
        texto += ", com o que você já tinha me ensinado." if levados else "."
        texto += " Pode seguir perguntando normalmente."
        return Saida([texto])
    from agente_trafego.onboarding import ROTULO_BOTAO, criar_link

    url = await criar_link(session, novo, agora)
    texto += " Falta só conectar o seu Facebook de novo por aqui, para eu enxergar as suas contas."
    return Saida([texto], link=(ROTULO_BOTAO, url) if url else None)


async def _levar_memoria(
    session: AsyncSession, contas_antigas: list[ContaAnuncio], antigo: Usuario, novo: Usuario
) -> int:
    """Ensinamentos, opiniões, vendas e verba do mês de cada conta, pela conta da Meta."""
    if not contas_antigas:
        return 0
    destino = {
        (c.plataforma, c.conta_externa_id): c
        for c in await session.scalars(
            select(ContaAnuncio).where(ContaAnuncio.organizacao_id == novo.organizacao_id)
        )
    }
    mapa = {c.id: destino.get((c.plataforma, c.conta_externa_id)) for c in contas_antigas}
    levados = 0
    for antiga in contas_antigas:
        nova = mapa[antiga.id]
        if nova is None:
            continue
        if antiga.verba_mensal and not nova.verba_mensal:
            nova.verba_mensal, nova.meta_resultados_mes = (
                antiga.verba_mensal,
                antiga.meta_resultados_mes,
            )
            nova.verba_definida_por_id, nova.verba_definida_em = novo.id, antiga.verba_definida_em
            levados += 1
        if antiga.verba_perguntada_em and not nova.verba_perguntada_em:
            nova.verba_perguntada_em = antiga.verba_perguntada_em
    filtro = lambda m: m.organizacao_id == antigo.organizacao_id
    for f in await session.scalars(select(FatoCliente).where(
            filtro(FatoCliente), FatoCliente.conta_id.is_not(None), FatoCliente.ativo.is_(True))):  # fmt: skip
        nova = mapa.get(f.conta_id)
        if nova is None:
            continue
        session.add(FatoCliente(organizacao_id=novo.organizacao_id, conta_id=nova.id,
                                cliente_id=nova.cliente_id, objeto_externo_id=f.objeto_externo_id,
                                tipo=f.tipo, texto=f.texto, valido_ate=f.valido_ate,
                                criado_por_id=novo.id, canal=f.canal))  # fmt: skip
        levados += 1
    for o in await session.scalars(select(OpiniaoGestor).where(filtro(OpiniaoGestor))):
        nova = mapa.get(o.conta_id)
        if nova is None:
            continue
        session.add(OpiniaoGestor(organizacao_id=novo.organizacao_id, conta_id=nova.id,
                                  usuario_id=novo.id, tipo_sugestao=o.tipo_sugestao,
                                  objeto_externo_id=o.objeto_externo_id, sugestao=o.sugestao,
                                  decisao=o.decisao, motivo=o.motivo))  # fmt: skip
        levados += 1
    for v in await session.scalars(select(VendaInformada).where(filtro(VendaInformada))):
        nova = mapa.get(v.conta_id) if v.conta_id else None
        if nova is None:
            continue
        session.add(VendaInformada(organizacao_id=novo.organizacao_id, conta_id=nova.id,
                                   cliente_id=nova.cliente_id,
                                   campanha_externo_id=v.campanha_externo_id,
                                   quantidade=v.quantidade, valor=v.valor, data=v.data,
                                   informado_por_id=novo.id))  # fmt: skip
        levados += 1
    await session.flush()
    return levados


async def _coletar_sem_dados(session, novo: Usuario, fabrica, token: str, agora) -> None:
    """Contas que chegaram ao espaço da agência sem números ganham os últimos 30 dias."""
    contas = [c for c in await contas_visiveis(session, novo) if c.status == StatusConta.ATIVA]
    com_dados = set(await session.scalars(
        select(ObjetoAnuncio.conta_id).join(
            MetricaDiaria, (MetricaDiaria.organizacao_id == ObjetoAnuncio.organizacao_id)
            & (MetricaDiaria.objeto_id == ObjetoAnuncio.id),
        ).where(ObjetoAnuncio.organizacao_id == novo.organizacao_id).distinct()
    ))  # fmt: skip
    for conta in [c for c in contas if c.id not in com_dados][:MAX_COLETAS]:
        try:
            async with session.begin_nested():
                await coletar_conta(session, conta, fabrica(token), dias=DIAS_COLETA,
                                    hoje=agora.date())  # fmt: skip
        except Exception:
            log.exception("coleta ao entrar no time falhou (conta=%s)", conta.id)
