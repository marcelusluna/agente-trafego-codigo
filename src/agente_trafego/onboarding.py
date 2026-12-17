"""Entrada de um gestor novo pelo WhatsApp (ARQUITETURA.md, seções 4.3, 5.4 e 7.13).

Simples de propósito: o gestor escreve, a IA pede para conectar o Facebook com um botão,
e depois da conexão ele já conversa sobre as contas que o Facebook dele enxerga.

- Número desconhecido ganha um espaço próprio (organização) com ele como admin.
- O link de conexão é de uso único, ligado ao usuário, e vence em 15 minutos. Só o hash
  do segredo fica no banco.
"""

import hashlib
import logging
import secrets
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego import telefone
from agente_trafego.config import Settings, get_settings
from agente_trafego.db.models import (
    Conexao,
    DirecaoMensagem,
    LinkConexao,
    MensagemWhatsApp,
    Organizacao,
    Papel,
    Plataforma,
    StatusConexao,
    Usuario,
)
from agente_trafego.grafos.comando.estado import Saida

log = logging.getLogger(__name__)

VALIDADE_LINK = timedelta(minutes=15)
ROTULO_BOTAO = "Conectar Facebook"


async def criar_espaco(
    session: AsyncSession, numero: str, nome: str | None
) -> tuple[Usuario, Organizacao]:
    """Espaço novo para quem escreveu pela primeira vez, com ele como admin."""
    nome = (nome or "").strip()[:100] or "Gestor"
    org = Organizacao(nome=f"Espaço de {nome}")
    session.add(org)
    await session.flush()
    usuario = Usuario(organizacao_id=org.id, nome=nome, papel=Papel.ADMIN,
                      telefone_whatsapp=telefone.normalizar(numero))  # fmt: skip
    session.add(usuario)
    await session.flush()
    return usuario, org


def _hash(segredo: str) -> str:
    return hashlib.sha256(segredo.encode()).hexdigest()


async def conexao_ativa(session: AsyncSession, usuario: Usuario) -> Conexao | None:
    return await session.scalar(
        select(Conexao).where(
            Conexao.organizacao_id == usuario.organizacao_id,
            Conexao.usuario_id == usuario.id,
            Conexao.plataforma == Plataforma.META,
            Conexao.status == StatusConexao.ATIVA,
        )
    )


async def criar_link(
    session: AsyncSession, usuario: Usuario, agora: datetime, settings: Settings | None = None
) -> str | None:
    """URL de uso único para o usuário conectar o Facebook (None sem endereço público)."""
    s = settings or get_settings()
    if not s.app_url_publica:
        return None
    segredo = secrets.token_urlsafe(32)
    session.add(LinkConexao(organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
                            segredo_hash=_hash(segredo), expira_em=agora + VALIDADE_LINK))  # fmt: skip
    await session.flush()
    return f"{s.app_url_publica.rstrip('/')}/conexao/meta/iniciar?t={segredo}"


async def link_valido(session: AsyncSession, segredo: str, agora: datetime) -> LinkConexao | None:
    """O link existe, não foi usado e não venceu (não consome)."""
    return await session.scalar(
        select(LinkConexao).where(
            LinkConexao.segredo_hash == _hash(segredo),
            LinkConexao.usado_em.is_(None),
            LinkConexao.expira_em > agora,
        )
    )


async def consumir_link(session: AsyncSession, segredo: str, agora: datetime) -> Usuario | None:
    """Marca o link como usado, de forma atômica, e devolve o dono. None se já usado,
    vencido ou inexistente: o mesmo link nunca conecta duas vezes."""
    linha = (
        await session.execute(
            update(LinkConexao)
            .where(
                LinkConexao.segredo_hash == _hash(segredo),
                LinkConexao.usado_em.is_(None),
                LinkConexao.expira_em > agora,
            )
            .values(usado_em=agora)
            .returning(LinkConexao.organizacao_id, LinkConexao.usuario_id)
        )
    ).first()
    if linha is None:
        return None
    return await session.scalar(
        select(Usuario).where(Usuario.organizacao_id == linha[0], Usuario.id == linha[1])
    )


SISTEMA_SEM_CONEXAO = """Você é o copiloto de tráfego da Luna no WhatsApp. O usuário ainda \
não conectou o Facebook{vencido}, então você não enxerga nenhuma conta de anúncio dele e não \
pode analisar nada. Logo abaixo da sua resposta vai um botão "Conectar Facebook" com um \
link novo, que vale 15 minutos.

Responda à última mensagem dele como uma pessoa atenta responderia, em no máximo duas frases \
curtas. Se ele pediu o botão ou o link, só confirme que está aqui embaixo. Se perguntou o que \
você faz, se é seguro ou o que você enxerga: você analisa as contas junto com ele, só lê, vê \
apenas as contas que o Facebook dele já enxerga e nada muda nelas sem ele pedir. Se pediu \
análise de alguma conta, diga que consegue assim que ele conectar. Não repita apresentação \
que você já fez. Não invente dados. Português do Brasil, sem emojis, sem travessão."""


async def _ja_falou(session: AsyncSession, usuario: Usuario) -> bool:
    return bool(
        await session.scalar(
            select(MensagemWhatsApp.id)
            .where(
                MensagemWhatsApp.organizacao_id == usuario.organizacao_id,
                MensagemWhatsApp.usuario_id == usuario.id,
                MensagemWhatsApp.direcao == DirecaoMensagem.SAIDA,
            )
            .limit(1)
        )
    )


async def _resposta_curta(
    session: AsyncSession, usuario: Usuario, texto: str, llm, vencido: bool
) -> str | None:
    """Resposta ao que o usuário escreveu, sem repetir a apresentação. None se o LLM falhar."""
    recentes = (
        await session.scalars(
            select(MensagemWhatsApp)
            .where(
                MensagemWhatsApp.organizacao_id == usuario.organizacao_id,
                MensagemWhatsApp.usuario_id == usuario.id,
            )
            .order_by(MensagemWhatsApp.criado_em.desc())
            .limit(6)
        )
    ).all()
    historico = "\n".join(
        f"{'Você' if m.direcao == DirecaoMensagem.SAIDA else 'Usuário'}: {m.conteudo or ''}"
        for m in reversed(recentes)
    )
    pedido = f"Conversa até aqui:\n{historico}\n\nÚltima mensagem do usuário: {texto}"
    sistema = SISTEMA_SEM_CONEXAO.format(vencido=" (o acesso anterior venceu)" if vencido else "")
    try:
        r = await llm.gerar([{"role": "user", "content": pedido}], system=sistema, max_tokens=300)
    except Exception:
        log.warning("resposta curta do onboarding falhou", exc_info=True)
        return None
    from agente_trafego.grafos.comando.copiloto import limpar

    return limpar(r.texto) or None


async def pedir_conexao(
    session: AsyncSession,
    usuario: Usuario,
    agora: datetime,
    settings: Settings | None = None,
    *,
    texto: str = "",
    llm=None,
) -> Saida:
    """Resposta para quem ainda não conectou o Facebook (ou deixou vencer).

    A apresentação vai só no primeiro contato. Depois, a IA responde ao que a pessoa
    escreveu e manda um botão novo, sem repetir o roteiro."""
    expirada = await session.scalar(
        select(Conexao.id).where(
            Conexao.organizacao_id == usuario.organizacao_id,
            Conexao.usuario_id == usuario.id,
            Conexao.status != StatusConexao.ATIVA,
        )
    )
    primeiro = usuario.nome.split()[0] if usuario.nome else ""
    ja_falou = await _ja_falou(session, usuario)
    if ja_falou:
        curta = (
            await _resposta_curta(session, usuario, texto, llm, bool(expirada))
            if (llm and texto)
            else None
        )
        textos = [curta or "Aqui vai um link novo para conectar o Facebook. Ele vale 15 minutos."]
    elif expirada:
        textos = [(f"{primeiro}, o acesso ao seu Facebook venceu, então parei de olhar as contas. "
                  "Conecta de novo pelo botão (o link vale 15 minutos).")]  # fmt: skip
    else:
        textos = [
            (
                f"Oi, {primeiro}! Sou o copiloto de tráfego da Luna. Analiso suas contas de anúncio "
                "junto com você, e nada muda nelas sem você pedir."
            ),
            (
                "Pra começar, conecta o Facebook que você usa no Gerenciador de Anúncios. Eu vejo "
                "só as contas que ele já enxerga. O link vale 15 minutos."
            ),
        ]
    url = await criar_link(session, usuario, agora, settings)
    if url is None:
        indisponivel = (
            "A conexão com o Facebook ainda não está disponível. Te aviso assim que estiver."
        )
        return Saida([*(textos if (expirada or ja_falou) else textos[:1]), indisponivel])
    return Saida(textos, link=(ROTULO_BOTAO, url))


async def oferecer_reconexao(
    session: AsyncSession, usuario: Usuario, agora: datetime, settings: Settings | None = None
) -> Saida:
    """Botão novo para quem já está conectado e quer trocar de login ou liberar mais ativos.
    A conexão nova substitui a anterior e refaz a lista de contas que ele enxerga."""
    url = await criar_link(session, usuario, agora, settings)
    if url is None:
        return Saida(["A conexão com o Facebook não está disponível agora. Tenta daqui a pouco."])
    return Saida(
        [
            (
                "Aqui vai o botão para conectar de novo. Pode entrar com outro login e liberar "
                "páginas ou contas novas; a conexão nova substitui a atual. O link vale 15 minutos."
            )
        ],
        link=(ROTULO_BOTAO, url),
    )
