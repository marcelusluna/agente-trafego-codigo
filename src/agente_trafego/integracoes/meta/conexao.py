"""Conexão de cada usuário com a Meta (ARQUITETURA.md, seção 4.3).

Cada gestor conecta o próprio Facebook. O token é o dele, guardado cifrado, e ele
enxerga exatamente as contas de anúncio que o perfil dele enxerga na Meta: a cada
conexão, as contas são gravadas na organização e os acessos do usuário são refeitos.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.contas import gravar_contas_meta
from agente_trafego.db.models import (
    AcessoConta,
    Conexao,
    ContaAnuncio,
    Plataforma,
    StatusConexao,
    Usuario,
)
from agente_trafego.integracoes.meta.cliente import ContaMeta, ErroMeta, FabricaMeta, InfoToken
from agente_trafego.seguranca.cripto import Cifrador


class SemConexaoMeta(Exception):
    """O usuário (ou a organização) ainda não conectou o Facebook, ou a conexão expirou."""


@dataclass(frozen=True)
class ResultadoConexao:
    conexao_id: uuid.UUID
    info: InfoToken
    contas: list[ContaMeta]


def contexto_cripto(organizacao_id: uuid.UUID, plataforma: Plataforma) -> dict[str, str]:
    return {"organizacao_id": str(organizacao_id), "plataforma": plataforma.value}


async def conexao_do_usuario(session: AsyncSession, usuario: Usuario) -> Conexao | None:
    return await session.scalar(
        select(Conexao).where(
            Conexao.organizacao_id == usuario.organizacao_id,
            Conexao.usuario_id == usuario.id,
            Conexao.plataforma == Plataforma.META,
        )
    )


async def conectar_meta(
    session: AsyncSession,
    *,
    usuario: Usuario,
    token: str,
    cifrador: Cifrador,
    fabrica_meta: FabricaMeta,
    business_id: str | None = None,
) -> ResultadoConexao:
    """Valida o token na Meta, lista as contas e só então grava o token cifrado, as
    contas e os acessos do usuário. Reconectar substitui o token e refaz os acessos.
    Levanta ErroMeta se o token não servir."""
    token = token.strip()
    api = fabrica_meta(token)
    info = await api.inspecionar_token()
    contas = await api.listar_contas()

    org = usuario.organizacao_id
    cifrado = await cifrador.cifrar(token, contexto_cripto(org, Plataforma.META))
    conexao = await conexao_do_usuario(session, usuario)
    if conexao is None:
        conexao = Conexao(organizacao_id=org, usuario_id=usuario.id,
                          plataforma=Plataforma.META, token_criptografado="")  # fmt: skip
        session.add(conexao)
    conexao.token_criptografado = cifrado
    conexao.expira_em = info.expira_em
    conexao.status = StatusConexao.ATIVA
    conexao.aviso_vencimento_em = None
    conexao.meta_usuario_id = info.usuario_id or None
    if business_id is None:
        negocios = {c.business_id for c in contas if c.business_id}
        business_id = negocios.pop() if len(negocios) == 1 else None
    conexao.business_id = business_id
    await session.flush()

    gravadas = await gravar_contas_meta(session, organizacao_id=org, contas=contas)
    await session.execute(
        delete(AcessoConta).where(
            AcessoConta.organizacao_id == org, AcessoConta.usuario_id == usuario.id
        )
    )
    if gravadas:
        await session.execute(
            insert(AcessoConta).values(
                [
                    {
                        "organizacao_id": org,
                        "usuario_id": usuario.id,
                        "conta_id": c.id,
                        "conexao_id": conexao.id,
                    }
                    for c in gravadas
                ]
            )
        )
    await session.flush()
    return ResultadoConexao(conexao_id=conexao.id, info=info, contas=contas)


async def _decifrar(session: AsyncSession, conexao: Conexao | None, cifrador: Cifrador) -> str:
    if conexao is None or conexao.status != StatusConexao.ATIVA:
        raise SemConexaoMeta("Facebook não conectado ou conexão expirada")
    return await cifrador.decifrar(
        conexao.token_criptografado, contexto_cripto(conexao.organizacao_id, Plataforma.META)
    )


async def token_do_usuario(session: AsyncSession, usuario: Usuario, cifrador: Cifrador) -> str:
    return await _decifrar(session, await conexao_do_usuario(session, usuario), cifrador)


async def token_da_conta(session: AsyncSession, conta: ContaAnuncio, cifrador: Cifrador) -> str:
    """Token de um usuário ativo cujo Facebook enxerga a conta (o mais recente)."""
    conexao = await session.scalar(
        select(Conexao)
        .join(
            AcessoConta,
            (AcessoConta.organizacao_id == Conexao.organizacao_id)
            & (AcessoConta.conexao_id == Conexao.id),
        )
        .where(
            AcessoConta.organizacao_id == conta.organizacao_id,
            AcessoConta.conta_id == conta.id,
            Conexao.status == StatusConexao.ATIVA,
        )
        .order_by(Conexao.atualizado_em.desc())
        .limit(1)
    )
    return await _decifrar(session, conexao, cifrador)


async def token_meta(
    session: AsyncSession, *, organizacao_id: uuid.UUID, cifrador: Cifrador
) -> str:
    """Token de uma conexão ativa da organização (a mais recente), para scripts."""
    conexao = await session.scalar(
        select(Conexao)
        .where(
            Conexao.organizacao_id == organizacao_id,
            Conexao.plataforma == Plataforma.META,
            Conexao.status == StatusConexao.ATIVA,
        )
        .order_by(Conexao.atualizado_em.desc())
        .limit(1)
    )
    return await _decifrar(session, conexao, cifrador)


async def meta_listar_contas(
    session: AsyncSession,
    *,
    usuario: Usuario,
    cifrador: Cifrador,
    fabrica_meta: FabricaMeta,
) -> list[ContaMeta]:
    """Contas de anúncio que o Facebook do usuário enxerga agora."""
    conexao = await conexao_do_usuario(session, usuario)
    token = await _decifrar(session, conexao, cifrador)
    try:
        return await fabrica_meta(token).listar_contas()
    except ErroMeta as e:
        if e.token_invalido:
            # Token vencido ou revogado: marca para o usuário reconectar.
            conexao.status = StatusConexao.EXPIRADA
            await session.flush()
            raise SemConexaoMeta("O acesso ao Facebook expirou ou foi revogado.") from e
        raise
