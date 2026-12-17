"""Clientes, carteiras, contas de anúncio, regras e autonomia (ARQUITETURA.md, seções 4 e 8.2).

Toda função recebe `organizacao_id` (ou um usuário, de onde ele sai) e filtra por ele:
nenhuma consulta daqui cruza organizações (princípio 5 da seção 2). As FKs compostas do
banco são a segunda barreira.
"""

import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.models import (
    AcessoConta,
    Carteira,
    Cliente,
    ContaAnuncio,
    HistoricoAutonomia,
    MetricaPrincipal,
    Papel,
    Plataforma,
    RegraConta,
    StatusConta,
    StatusUsuario,
    Usuario,
)
from agente_trafego.decisao.regras import LimitesConta, RegrasConta
from agente_trafego.integracoes.meta.cliente import ContaMeta
from agente_trafego.memoria.ficha import FichaCliente
from agente_trafego.seguranca.permissoes import SUPERVISAO, Acao, pode

PAPEIS_GESTOR = {Papel.GESTOR, Papel.COORDENADOR, Papel.ADMIN}
PAPEIS_COORDENADOR = {Papel.COORDENADOR, Papel.ADMIN}


class ErroCadastro(ValueError):
    """Dado que viola uma regra de negócio (papel errado, item de outra organização etc.)."""


class SemPermissao(PermissionError):
    """O usuário não tem permissão para a ação (seção 4.3)."""


# --- clientes ---


async def criar_cliente(
    session: AsyncSession,
    *,
    organizacao_id: uuid.UUID,
    nome: str,
    apelidos: list[str] | None = None,
    nicho: str | None = None,
    ficha: FichaCliente | None = None,
) -> Cliente:
    cliente = Cliente(
        organizacao_id=organizacao_id,
        nome=nome.strip(),
        apelidos=[a.strip() for a in apelidos or [] if a.strip()],
        nicho=nicho,
        ficha=(ficha or FichaCliente()).model_dump(mode="json", exclude_defaults=True),
    )
    session.add(cliente)
    await session.flush()
    return cliente


async def cliente_por_nome(
    session: AsyncSession, *, organizacao_id: uuid.UUID, nome: str
) -> Cliente | None:
    """Busca pelo nome ou por um apelido, sem diferenciar maiúsculas."""
    alvo = nome.strip().lower()
    apelido = func.unnest(Cliente.apelidos).table_valued("valor").render_derived()
    return await session.scalar(
        select(Cliente).where(
            Cliente.organizacao_id == organizacao_id,
            or_(
                func.lower(Cliente.nome) == alvo,
                select(apelido.c.valor).where(func.lower(apelido.c.valor) == alvo).exists(),
            ),
        )
    )


async def listar_clientes(session: AsyncSession, *, organizacao_id: uuid.UUID) -> list[Cliente]:
    r = await session.scalars(
        select(Cliente).where(Cliente.organizacao_id == organizacao_id).order_by(Cliente.nome)
    )
    return list(r)


# --- carteiras ---


async def _usuario_ativo(
    session: AsyncSession, organizacao_id: uuid.UUID, usuario_id: uuid.UUID
) -> Usuario | None:
    return await session.scalar(
        select(Usuario).where(
            Usuario.organizacao_id == organizacao_id,
            Usuario.id == usuario_id,
            Usuario.status == StatusUsuario.ATIVO,
        )
    )


async def atribuir_carteira(
    session: AsyncSession,
    *,
    organizacao_id: uuid.UUID,
    cliente_id: uuid.UUID,
    gestor_id: uuid.UUID,
    coordenador_id: uuid.UUID,
) -> Carteira:
    """Define (ou troca) o gestor e o coordenador de um cliente.

    Gestor pode ser gestor, coordenador ou admin; coordenador pode ser coordenador ou
    admin. Todos precisam estar ativos e na mesma organização do cliente.
    """
    cliente = await session.scalar(
        select(Cliente).where(Cliente.organizacao_id == organizacao_id, Cliente.id == cliente_id)
    )
    if cliente is None:
        raise ErroCadastro("cliente não encontrado nesta organização")
    gestor = await _usuario_ativo(session, organizacao_id, gestor_id)
    if gestor is None or gestor.papel not in PAPEIS_GESTOR:
        raise ErroCadastro("gestor precisa ser um usuário ativo (gestor, coordenador ou admin)")
    coord = await _usuario_ativo(session, organizacao_id, coordenador_id)
    if coord is None or coord.papel not in PAPEIS_COORDENADOR:
        raise ErroCadastro("coordenador precisa ser um usuário ativo (coordenador ou admin)")

    carteira = await carteira_do_cliente(
        session, organizacao_id=organizacao_id, cliente_id=cliente_id
    )
    if carteira is None:
        carteira = Carteira(organizacao_id=organizacao_id, cliente_id=cliente_id)
        session.add(carteira)
    carteira.gestor_id, carteira.coordenador_id = gestor_id, coordenador_id
    await session.flush()
    return carteira


async def carteira_do_cliente(
    session: AsyncSession, *, organizacao_id: uuid.UUID, cliente_id: uuid.UUID
) -> Carteira | None:
    return await session.scalar(
        select(Carteira).where(
            Carteira.organizacao_id == organizacao_id, Carteira.cliente_id == cliente_id
        )
    )


async def carteira_da_conta(session: AsyncSession, conta: ContaAnuncio) -> Carteira | None:
    if conta.cliente_id is None:
        return None
    return await carteira_do_cliente(
        session, organizacao_id=conta.organizacao_id, cliente_id=conta.cliente_id
    )


# --- contas de anúncio ---


async def gravar_contas_meta(
    session: AsyncSession, *, organizacao_id: uuid.UUID, contas: list[ContaMeta]
) -> list[ContaAnuncio]:
    """Grava ou atualiza as contas que a conexão Meta enxerga.

    Atualiza nome, moeda, fuso e status. Nunca mexe no cliente vinculado nem no nível de
    autonomia, então rodar de novo é seguro. Conta nova entra sem cliente, no nível 1.
    """
    if not contas:
        return []
    valores = [
        {
            "id": uuid.uuid4(),
            "organizacao_id": organizacao_id,
            "plataforma": Plataforma.META,
            "conta_externa_id": c.account_id,
            "nome": c.nome,
            "moeda": c.moeda,
            "fuso": c.fuso,
            "status": StatusConta(c.situacao),
        }
        for c in contas
    ]
    stmt = insert(ContaAnuncio).values(valores)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_contas_anuncio_organizacao_id_plataforma_conta_externa_id",
        set_={
            "nome": stmt.excluded.nome,
            "moeda": stmt.excluded.moeda,
            "fuso": stmt.excluded.fuso,
            "status": stmt.excluded.status,
            "atualizado_em": func.now(),
        },
    ).returning(ContaAnuncio)
    r = await session.scalars(stmt, execution_options={"populate_existing": True})
    return list(r)


async def conta_por_id(
    session: AsyncSession, *, organizacao_id: uuid.UUID, conta_id: uuid.UUID
) -> ContaAnuncio | None:
    return await session.scalar(
        select(ContaAnuncio).where(
            ContaAnuncio.organizacao_id == organizacao_id, ContaAnuncio.id == conta_id
        )
    )


async def conta_por_externo(
    session: AsyncSession,
    *,
    organizacao_id: uuid.UUID,
    plataforma: Plataforma,
    conta_externa_id: str,
) -> ContaAnuncio | None:
    return await session.scalar(
        select(ContaAnuncio).where(
            ContaAnuncio.organizacao_id == organizacao_id,
            ContaAnuncio.plataforma == plataforma,
            ContaAnuncio.conta_externa_id == conta_externa_id.removeprefix("act_"),
        )
    )


async def listar_contas(
    session: AsyncSession, *, organizacao_id: uuid.UUID, sem_cliente: bool = False
) -> list[ContaAnuncio]:
    q = select(ContaAnuncio).where(ContaAnuncio.organizacao_id == organizacao_id)
    if sem_cliente:
        q = q.where(ContaAnuncio.cliente_id.is_(None))
    return list(await session.scalars(q.order_by(ContaAnuncio.nome)))


async def vincular_conta(
    session: AsyncSession,
    *,
    organizacao_id: uuid.UUID,
    conta_id: uuid.UUID,
    cliente_id: uuid.UUID | None,
) -> ContaAnuncio:
    """Liga a conta a um cliente da mesma organização (None desfaz o vínculo)."""
    conta = await conta_por_id(session, organizacao_id=organizacao_id, conta_id=conta_id)
    if conta is None:
        raise ErroCadastro("conta não encontrada nesta organização")
    if cliente_id is not None:
        existe = await session.scalar(
            select(Cliente.id).where(
                Cliente.organizacao_id == organizacao_id, Cliente.id == cliente_id
            )
        )
        if existe is None:
            raise ErroCadastro("cliente não encontrado nesta organização")
    conta.cliente_id = cliente_id
    await session.flush()
    return conta


async def contas_visiveis(session: AsyncSession, usuario: Usuario) -> list[ContaAnuncio]:
    """Contas que o usuário pode consultar.

    Admin e coordenador veem todas as contas da organização. Gestor vê as contas que o
    Facebook dele enxerga (seção 4.3) e as da carteira dele; assistente, as do gestor
    responsável.
    """
    if usuario.status != StatusUsuario.ATIVO:
        return []
    q = select(ContaAnuncio).where(ContaAnuncio.organizacao_id == usuario.organizacao_id)
    if usuario.papel not in SUPERVISAO:
        donos = [usuario.id]
        if usuario.papel == Papel.ASSISTENTE:
            if usuario.gestor_responsavel_id is None:
                return []
            donos = [usuario.gestor_responsavel_id]
        da_carteira = (
            select(ContaAnuncio.id)
            .join(Carteira, (Carteira.organizacao_id == ContaAnuncio.organizacao_id)
                  & (Carteira.cliente_id == ContaAnuncio.cliente_id))
            .where(ContaAnuncio.organizacao_id == usuario.organizacao_id,
                   or_(Carteira.gestor_id.in_(donos), Carteira.coordenador_id == usuario.id))
        )  # fmt: skip
        do_facebook = select(AcessoConta.conta_id).where(
            AcessoConta.organizacao_id == usuario.organizacao_id,
            AcessoConta.usuario_id.in_(donos),
        )
        q = q.where(or_(ContaAnuncio.id.in_(da_carteira), ContaAnuncio.id.in_(do_facebook)))
    return list(await session.scalars(q.order_by(ContaAnuncio.nome)))


# --- regras e autonomia ---


async def _exigir(session: AsyncSession, usuario: Usuario, acao: Acao, conta: ContaAnuncio):
    carteira = await carteira_da_conta(session, conta)
    if not pode(usuario, acao, organizacao_id=conta.organizacao_id, carteira=carteira):
        raise SemPermissao(f"{usuario.papel.value} não pode {acao.value} nesta conta")


async def salvar_regras(
    session: AsyncSession,
    *,
    usuario: Usuario,
    conta: ContaAnuncio,
    limites: LimitesConta,
    motivo: str | None = None,
) -> RegraConta:
    """Grava uma versão nova das regras da conta, com o motivo. Só coordenador ou admin
    (seção 4.3)."""
    await _exigir(session, usuario, Acao.ALTERAR_REGRAS, conta)
    ultima = await session.scalar(
        select(func.max(RegraConta.versao)).where(
            RegraConta.organizacao_id == conta.organizacao_id, RegraConta.conta_id == conta.id
        )
    )
    regra = RegraConta(
        organizacao_id=conta.organizacao_id,
        conta_id=conta.id,
        versao=(ultima or 0) + 1,
        criado_por_id=usuario.id,
        motivo=motivo.strip() if motivo and motivo.strip() else None,
        **limites.model_dump(),
    )
    session.add(regra)
    await session.flush()
    return regra


async def versao_vigente(
    session: AsyncSession, *, organizacao_id: uuid.UUID, conta_id: uuid.UUID
) -> RegraConta | None:
    return await session.scalar(
        select(RegraConta)
        .where(RegraConta.organizacao_id == organizacao_id, RegraConta.conta_id == conta_id)
        .order_by(RegraConta.versao.desc())
        .limit(1)
    )


async def regras_vigentes(
    session: AsyncSession, *, organizacao_id: uuid.UUID, conta_id: uuid.UUID
) -> RegrasConta | None:
    """Regras que o motor de decisão usa: última versão dos limites + nível da conta."""
    linha = (
        await session.execute(
            select(RegraConta, ContaAnuncio.nivel_autonomia)
            .join(
                ContaAnuncio,
                (ContaAnuncio.organizacao_id == RegraConta.organizacao_id)
                & (ContaAnuncio.id == RegraConta.conta_id),
            )
            .where(RegraConta.organizacao_id == organizacao_id, RegraConta.conta_id == conta_id)
            .order_by(RegraConta.versao.desc())
            .limit(1)
        )
    ).first()
    if linha is None:
        return None
    regra, nivel = linha
    campos = {k: getattr(regra, k) for k in LimitesConta.model_fields}
    campos["metrica_principal"] = MetricaPrincipal(campos["metrica_principal"]).value
    return RegrasConta(**campos, nivel_autonomia=nivel)


async def alterar_nivel_autonomia(
    session: AsyncSession,
    *,
    usuario: Usuario,
    conta: ContaAnuncio,
    novo_nivel: int,
    motivo: str,
) -> HistoricoAutonomia:
    """Muda o nível de autonomia e registra quem mudou, quando e por quê (seção 4.4)."""
    await _exigir(session, usuario, Acao.ALTERAR_REGRAS, conta)
    if novo_nivel not in (1, 2, 3):
        raise ErroCadastro("nível de autonomia precisa ser 1, 2 ou 3")
    if not motivo.strip():
        raise ErroCadastro("informe o motivo da mudança de nível")
    # Trava a linha para que duas mudanças simultâneas não registrem um nível anterior errado.
    atual = await session.scalar(
        select(ContaAnuncio.nivel_autonomia)
        .where(ContaAnuncio.organizacao_id == conta.organizacao_id, ContaAnuncio.id == conta.id)
        .with_for_update()
    )
    if atual == novo_nivel:
        raise ErroCadastro(f"a conta já está no nível {novo_nivel}")
    conta.nivel_autonomia = novo_nivel
    registro = HistoricoAutonomia(
        organizacao_id=conta.organizacao_id,
        conta_id=conta.id,
        nivel_anterior=atual,
        nivel_novo=novo_nivel,
        alterado_por_id=usuario.id,
        motivo=motivo.strip(),
    )
    session.add(registro)
    await session.flush()
    return registro
