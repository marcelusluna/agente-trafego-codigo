import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from agente_trafego.db.models import (
    Organizacao,
    Papel,
    PlanoOrganizacao,
    StatusOrganizacao,
    StatusUsuario,
    Usuario,
)
from agente_trafego.db.repositorios import usuario_por_telefone


@pytest.fixture
async def org(session):
    o = Organizacao(nome="Agência Teste")
    session.add(o)
    await session.flush()
    return o


def usuario(org, tel="5511999998888", **kw):
    return Usuario(
        organizacao_id=org.id,
        nome=kw.pop("nome", "Ana"),
        papel=kw.pop("papel", Papel.GESTOR),
        telefone_whatsapp=tel,
        **kw,
    )


async def test_organizacao_com_defaults(session, org):
    obtida = await session.get(Organizacao, org.id)
    assert obtida.plano == PlanoOrganizacao.PILOTO
    assert obtida.status == StatusOrganizacao.ATIVO
    assert obtida.configuracoes == {}
    assert obtida.criado_em is not None


async def test_usuario_com_defaults(session, org):
    u = usuario(org)
    session.add(u)
    await session.flush()
    obtido = await session.scalar(
        select(Usuario).where(Usuario.telefone_whatsapp == "5511999998888")
    )
    assert obtido.id == u.id
    assert obtido.status == StatusUsuario.ATIVO
    assert obtido.papel == Papel.GESTOR


async def test_telefone_unico_na_plataforma_inteira(session, org):
    outra = Organizacao(nome="Outra")
    session.add(outra)
    await session.flush()
    session.add(usuario(org, "5511900000001"))
    await session.flush()
    session.add(usuario(outra, "5511900000001"))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_usuario_sem_telefone_e_permitido(session, org):
    session.add_all(
        [usuario(org, None, slack_user_id="U1"), usuario(org, None, slack_user_id="U2")]
    )
    await session.flush()


async def test_slack_id_unico_por_organizacao(session, org):
    session.add_all(
        [usuario(org, None, slack_user_id="U1"), usuario(org, None, slack_user_id="U1")]
    )
    with pytest.raises(IntegrityError):
        await session.flush()


@pytest.mark.parametrize("tel", ["+5511999998888", "11 99999-8888", "123"])
async def test_telefone_formato_invalido(session, org, tel):
    session.add(usuario(org, tel))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_usuario_por_telefone_traz_a_organizacao(session, org):
    u = usuario(org)
    session.add(u)
    await session.flush()
    achado = await usuario_por_telefone(session, "+55 11 9999-8888")  # sem o nono dígito
    assert achado is not None
    assert achado[0].id == u.id and achado[1].id == org.id
    assert await usuario_por_telefone(session, "5521977776666") is None
