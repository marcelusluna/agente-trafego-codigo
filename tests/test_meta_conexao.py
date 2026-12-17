import os

import pytest
from sqlalchemy import select

from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.models import (
    AcessoConta,
    Conexao,
    Organizacao,
    Papel,
    Plataforma,
    StatusConexao,
    Usuario,
)
from agente_trafego.integracoes.meta.cliente import ContaMeta, ErroMeta, InfoToken
from agente_trafego.integracoes.meta.conexao import (
    SemConexaoMeta,
    conectar_meta,
    contexto_cripto,
    meta_listar_contas,
    token_da_conta,
)
from agente_trafego.seguranca.cripto import CifradorLocal, ErroCripto

TOKEN = "EAAB-token-da-organizacao-A"


def conta(n, bm="111"):
    return ContaMeta(
        f"act_{n}", str(n), f"Conta {n}", "ativa", "BRL", "America/Sao_Paulo", bm, "BM"
    )


class FakeMeta:
    """Fábrica + API falsas. Registra com qual token cada chamada foi feita."""

    def __init__(self, contas=None, erro=None, erro_ao_listar=None):
        self.contas = contas if contas is not None else [conta(1), conta(2)]
        self.erro, self.erro_ao_listar = erro, erro_ao_listar
        self.tokens = []

    def __call__(self, token):
        self.tokens.append(token)
        return self

    async def inspecionar_token(self):
        if self.erro:
            raise self.erro
        return InfoToken("99", frozenset({"ads_read", "ads_management"}), None)

    async def listar_contas(self):
        if self.erro_ao_listar:
            raise self.erro_ao_listar
        return self.contas


@pytest.fixture
def cifrador():
    return CifradorLocal(os.urandom(32))


@pytest.fixture
async def gestores(session):
    """Duas agências; a A tem dois gestores, cada um com o próprio Facebook."""
    a, b = Organizacao(nome="Agência A"), Organizacao(nome="Agência B")
    session.add_all([a, b])
    await session.flush()
    g1 = Usuario(organizacao_id=a.id, nome="Ana", papel=Papel.GESTOR)
    g2 = Usuario(organizacao_id=a.id, nome="Bia", papel=Papel.GESTOR)
    gb = Usuario(organizacao_id=b.id, nome="Caio", papel=Papel.GESTOR)
    session.add_all([g1, g2, gb])
    await session.flush()
    return g1, g2, gb


async def conexao_de(session, usuario):
    return await session.scalar(select(Conexao).where(Conexao.usuario_id == usuario.id))


async def conectar(session, usuario, cifrador, meta=None, token=TOKEN):
    return await conectar_meta(session, usuario=usuario, token=token, cifrador=cifrador,
                               fabrica_meta=meta or FakeMeta())  # fmt: skip


async def test_conectar_grava_token_cifrado_contas_e_acessos(session, gestores, cifrador):
    g1, _, _ = gestores
    r = await conectar(session, g1, cifrador, token=f"  {TOKEN}\n")
    assert [c.id for c in r.contas] == ["act_1", "act_2"]
    c = await conexao_de(session, g1)
    assert c.plataforma == Plataforma.META and c.status == StatusConexao.ATIVA
    assert TOKEN not in c.token_criptografado and c.business_id == "111"
    ctx = contexto_cripto(g1.organizacao_id, Plataforma.META)
    assert await cifrador.decifrar(c.token_criptografado, ctx) == TOKEN
    assert sorted(x.nome for x in await contas_visiveis(session, g1)) == ["Conta 1", "Conta 2"]


async def test_cada_gestor_ve_so_o_que_o_proprio_facebook_ve(session, gestores, cifrador):
    g1, g2, _ = gestores
    await conectar(session, g1, cifrador, FakeMeta(contas=[conta(1), conta(2)]))
    await conectar(session, g2, cifrador, FakeMeta(contas=[conta(2), conta(3)]), token="T2")
    assert [x.nome for x in await contas_visiveis(session, g1)] == ["Conta 1", "Conta 2"]
    assert [x.nome for x in await contas_visiveis(session, g2)] == ["Conta 2", "Conta 3"]
    # a conta 2 é uma só na agência, vista pelos dois
    assert len({x.id for x in await contas_visiveis(session, g1)} |
               {x.id for x in await contas_visiveis(session, g2)}) == 3  # fmt: skip


async def test_reconectar_substitui_token_e_refaz_acessos(session, gestores, cifrador):
    g1, _, _ = gestores
    await conectar(session, g1, cifrador, FakeMeta(contas=[conta(1), conta(2)]))
    await conectar(session, g1, cifrador, FakeMeta(contas=[conta(2)]), token="NOVO")
    linhas = list(await session.scalars(select(Conexao).where(Conexao.usuario_id == g1.id)))
    assert len(linhas) == 1
    ctx = contexto_cripto(g1.organizacao_id, Plataforma.META)
    assert await cifrador.decifrar(linhas[0].token_criptografado, ctx) == "NOVO"
    # perdeu o acesso à conta 1 na Meta: perde na plataforma
    assert [x.nome for x in await contas_visiveis(session, g1)] == ["Conta 2"]


async def test_token_recusado_nao_grava_nada(session, gestores, cifrador):
    g1, _, _ = gestores
    with pytest.raises(ErroMeta):
        await conectar(session, g1, cifrador, FakeMeta(erro=ErroMeta("inválido", codigo=190)))
    assert await conexao_de(session, g1) is None
    assert await session.scalar(select(AcessoConta.conta_id)) is None


async def test_varias_bms_deixa_business_id_vazio(session, gestores, cifrador):
    g1, _, _ = gestores
    await conectar(session, g1, cifrador, FakeMeta(contas=[conta(1, "111"), conta(2, "222")]))
    assert (await conexao_de(session, g1)).business_id is None


async def test_listar_usa_o_token_do_proprio_usuario(session, gestores, cifrador):
    g1, g2, _ = gestores
    await conectar(session, g1, cifrador)
    await conectar(session, g2, cifrador, token="T2")
    meta = FakeMeta(contas=[conta(7)])
    contas = await meta_listar_contas(session, usuario=g2, cifrador=cifrador, fabrica_meta=meta)
    assert [c.id for c in contas] == ["act_7"] and meta.tokens == ["T2"]


async def test_usuario_sem_conexao_nao_usa_token_de_ninguem(session, gestores, cifrador):
    g1, g2, gb = gestores
    await conectar(session, g1, cifrador)
    for u in (g2, gb):
        meta = FakeMeta()
        with pytest.raises(SemConexaoMeta):
            await meta_listar_contas(session, usuario=u, cifrador=cifrador, fabrica_meta=meta)
        assert meta.tokens == []


async def test_token_da_conta_vem_de_quem_enxerga_a_conta(session, gestores, cifrador):
    g1, _, gb = gestores
    await conectar(session, g1, cifrador, FakeMeta(contas=[conta(1)]))
    await conectar(session, gb, cifrador, FakeMeta(contas=[conta(1)]), token="TB")
    conta_a = (await contas_visiveis(session, g1))[0]
    conta_b = (await contas_visiveis(session, gb))[0]
    assert conta_a.id != conta_b.id  # mesma conta da Meta, uma por agência
    assert await token_da_conta(session, conta_a, cifrador) == TOKEN
    assert await token_da_conta(session, conta_b, cifrador) == "TB"


async def test_token_copiado_para_outra_organizacao_nao_abre(session, gestores, cifrador):
    g1, _, gb = gestores
    await conectar(session, g1, cifrador)
    roubado = (await conexao_de(session, g1)).token_criptografado
    session.add(Conexao(organizacao_id=gb.organizacao_id, usuario_id=gb.id,
                        plataforma=Plataforma.META, token_criptografado=roubado))  # fmt: skip
    await session.flush()
    with pytest.raises(ErroCripto):
        await meta_listar_contas(session, usuario=gb, cifrador=cifrador, fabrica_meta=FakeMeta())


async def test_token_expirado_marca_conexao(session, gestores, cifrador):
    g1, _, _ = gestores
    await conectar(session, g1, cifrador)
    meta = FakeMeta(erro_ao_listar=ErroMeta("Session has expired", codigo=190, subcodigo=463))
    with pytest.raises(SemConexaoMeta):
        await meta_listar_contas(session, usuario=g1, cifrador=cifrador, fabrica_meta=meta)
    assert (await conexao_de(session, g1)).status == StatusConexao.EXPIRADA
    with pytest.raises(SemConexaoMeta):
        await meta_listar_contas(session, usuario=g1, cifrador=cifrador, fabrica_meta=FakeMeta())


async def test_outros_erros_da_meta_nao_derrubam_a_conexao(session, gestores, cifrador):
    g1, _, _ = gestores
    await conectar(session, g1, cifrador)
    meta = FakeMeta(erro_ao_listar=ErroMeta("User request limit reached", codigo=17))
    with pytest.raises(ErroMeta):
        await meta_listar_contas(session, usuario=g1, cifrador=cifrador, fabrica_meta=meta)
    assert (await conexao_de(session, g1)).status == StatusConexao.ATIVA
