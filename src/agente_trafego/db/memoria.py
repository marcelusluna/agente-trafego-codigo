"""Gravação e leitura do que o gestor ensina à IA (ARQUITETURA.md, seções 10.1 e 10.4).

Quem pode ensinar: quem enxerga a conta (`contas_visiveis`). Nada é apagado: remover um
ensinamento desativa, para o histórico continuar auditável. Todo ensinamento sobre um
objeto (campanha, conjunto ou anúncio) confere se o objeto existe na conta, para um id
digitado errado não virar uma proteção que não protege nada.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.contas import ErroCadastro, SemPermissao, contas_visiveis
from agente_trafego.db.models import (
    ContaAnuncio,
    DecisaoGestor,
    FatoCliente,
    ObjetoAnuncio,
    OpiniaoGestor,
    TipoFato,
    Usuario,
    VendaInformada,
)


async def exigir_acesso(session: AsyncSession, usuario: Usuario, conta: ContaAnuncio) -> None:
    if conta.id not in {c.id for c in await contas_visiveis(session, usuario)}:
        raise SemPermissao("você não enxerga esta conta")


async def objeto_da_conta(
    session: AsyncSession, conta: ContaAnuncio, externo_id: str
) -> ObjetoAnuncio:
    externo_id = externo_id.strip()
    obj = await session.scalar(
        select(ObjetoAnuncio).where(
            ObjetoAnuncio.organizacao_id == conta.organizacao_id,
            ObjetoAnuncio.conta_id == conta.id,
            ObjetoAnuncio.externo_id == externo_id,
        )
    )
    if obj is None:
        raise ErroCadastro(f"não achei a campanha, conjunto ou anúncio {externo_id} nesta conta")
    return obj


async def registrar_fato(
    session: AsyncSession,
    *,
    usuario: Usuario,
    conta: ContaAnuncio,
    tipo: TipoFato,
    texto: str,
    objeto_externo_id: str | None = None,
    valido_ate: datetime | None = None,
    do_cliente: bool = False,
    substitui_id: uuid.UUID | None = None,
    canal: str = "script",
) -> FatoCliente:
    """Grava um ensinamento. `do_cliente` vale para todas as contas do cliente."""
    await exigir_acesso(session, usuario, conta)
    if not texto.strip():
        raise ErroCadastro("o ensinamento precisa de um texto")
    if tipo == TipoFato.PROTECAO and not objeto_externo_id:
        raise ErroCadastro("diga qual campanha, conjunto ou anúncio proteger")
    if objeto_externo_id:
        await objeto_da_conta(session, conta, objeto_externo_id)
    if do_cliente and conta.cliente_id is None:
        raise ErroCadastro("a conta ainda não está vinculada a um cliente")
    fato = FatoCliente(
        organizacao_id=conta.organizacao_id,
        cliente_id=conta.cliente_id if do_cliente else None,
        conta_id=None if do_cliente else conta.id,
        objeto_externo_id=objeto_externo_id.strip() if objeto_externo_id else None,
        tipo=tipo,
        texto=texto.strip(),
        valido_ate=valido_ate,
        criado_por_id=usuario.id,
        canal=canal,
        substitui_id=substitui_id,
    )
    session.add(fato)
    if substitui_id is not None:
        antigo = await session.get(FatoCliente, substitui_id)
        if antigo is not None and antigo.organizacao_id == conta.organizacao_id:
            antigo.ativo = False
    await session.flush()
    return fato


def _filtro_da_conta(modelo, conta: ContaAnuncio):
    alvos = [modelo.conta_id == conta.id]
    if conta.cliente_id is not None:
        alvos.append(modelo.cliente_id == conta.cliente_id)
    return (modelo.organizacao_id == conta.organizacao_id) & or_(*alvos)


async def fatos_vigentes(
    session: AsyncSession, conta: ContaAnuncio, agora: datetime
) -> list[FatoCliente]:
    """Ensinamentos ativos e dentro da validade, da conta e do cliente dela."""
    return list(
        await session.scalars(
            select(FatoCliente)
            .where(
                _filtro_da_conta(FatoCliente, conta),
                FatoCliente.ativo.is_(True),
                or_(FatoCliente.valido_ate.is_(None), FatoCliente.valido_ate > agora),
            )
            .order_by(FatoCliente.criado_em.desc(), FatoCliente.id)
        )
    )


async def desativar_fato(
    session: AsyncSession, *, usuario: Usuario, conta: ContaAnuncio, fato_id: uuid.UUID
) -> FatoCliente:
    await exigir_acesso(session, usuario, conta)
    fato = await session.get(FatoCliente, fato_id)
    if (
        fato is None
        or fato.organizacao_id != conta.organizacao_id
        or (fato.conta_id != conta.id and fato.cliente_id != conta.cliente_id)
    ):
        raise ErroCadastro("ensinamento não encontrado nesta conta")
    fato.ativo = False
    await session.flush()
    return fato


async def registrar_opiniao(
    session: AsyncSession,
    *,
    usuario: Usuario,
    conta: ContaAnuncio,
    tipo_sugestao: str,
    decisao: DecisaoGestor,
    motivo: str,
    objeto_externo_id: str | None = None,
    sugestao: dict | None = None,
) -> OpiniaoGestor:
    await exigir_acesso(session, usuario, conta)
    if not motivo.strip():
        raise ErroCadastro("conte o motivo: é com ele que a IA aprende")
    if objeto_externo_id:
        await objeto_da_conta(session, conta, objeto_externo_id)
    opiniao = OpiniaoGestor(
        organizacao_id=conta.organizacao_id,
        conta_id=conta.id,
        usuario_id=usuario.id,
        tipo_sugestao=tipo_sugestao,
        objeto_externo_id=objeto_externo_id.strip() if objeto_externo_id else None,
        sugestao=sugestao or {},
        decisao=decisao,
        motivo=motivo.strip(),
    )
    session.add(opiniao)
    await session.flush()
    return opiniao


async def opinioes_desde(
    session: AsyncSession, conta: ContaAnuncio, desde: datetime
) -> list[OpiniaoGestor]:
    return list(
        await session.scalars(
            select(OpiniaoGestor)
            .where(
                OpiniaoGestor.organizacao_id == conta.organizacao_id,
                OpiniaoGestor.conta_id == conta.id,
                OpiniaoGestor.criado_em >= desde,
            )
            .order_by(OpiniaoGestor.criado_em, OpiniaoGestor.id)
        )
    )


async def registrar_venda(
    session: AsyncSession,
    *,
    usuario: Usuario,
    conta: ContaAnuncio,
    quantidade: int,
    data: date,
    valor: Decimal | None = None,
    campanha_externo_id: str | None = None,
) -> VendaInformada:
    await exigir_acesso(session, usuario, conta)
    if quantidade <= 0:
        raise ErroCadastro("a quantidade de vendas precisa ser maior que zero")
    if valor is not None and valor < 0:
        raise ErroCadastro("o valor das vendas não pode ser negativo")
    if campanha_externo_id:
        await objeto_da_conta(session, conta, campanha_externo_id)
    venda = VendaInformada(
        organizacao_id=conta.organizacao_id,
        cliente_id=conta.cliente_id,
        conta_id=conta.id,
        campanha_externo_id=campanha_externo_id,
        quantidade=quantidade,
        valor=valor,
        data=data,
        informado_por_id=usuario.id,
    )
    session.add(venda)
    await session.flush()
    return venda


async def vendas_no_periodo(
    session: AsyncSession, conta: ContaAnuncio, inicio: date, fim: date
) -> list[VendaInformada]:
    return list(
        await session.scalars(
            select(VendaInformada)
            .where(
                VendaInformada.organizacao_id == conta.organizacao_id,
                VendaInformada.conta_id == conta.id,
                VendaInformada.data >= inicio,
                VendaInformada.data <= fim,
            )
            .order_by(VendaInformada.data, VendaInformada.id)
        )
    )
