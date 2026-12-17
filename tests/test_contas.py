from dataclasses import replace
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from agente_trafego.db import contas as repo
from agente_trafego.db.models import (
    Carteira,
    ContaAnuncio,
    HistoricoAutonomia,
    Organizacao,
    Papel,
    Plataforma,
    RegraConta,
    StatusConta,
    Usuario,
)
from agente_trafego.decisao.regras import LimitesConta
from agente_trafego.integracoes.meta.cliente import ContaMeta
from agente_trafego.memoria.ficha import FichaCliente
from agente_trafego.seguranca.permissoes import Acao, pode

LIMITES = LimitesConta(
    metrica_principal="cpa",
    alvo_cpa=Decimal(40),
    teto_orcamento_diario=Decimal(500),
    teto_orcamento_mensal=Decimal(12000),
)


def meta(n, situacao="ativa", nome=None):
    return ContaMeta(
        f"act_{n}",
        str(n),
        nome or f"Conta {n}",
        "x",
        "BRL",
        "America/Sao_Paulo",
        "1",
        "BM",
        situacao,
    )


class Agencia:
    """Uma organização com um usuário de cada papel, um cliente, carteira e uma conta."""

    @classmethod
    async def criar(cls, session, nome, tel_base):
        self = cls()
        self.org = Organizacao(nome=nome)
        session.add(self.org)
        await session.flush()

        def u(n, papel, **kw):
            return Usuario(organizacao_id=self.org.id, nome=n, papel=papel, **kw)

        self.admin = u("Admin", Papel.ADMIN)
        self.coord = u("Coord", Papel.COORDENADOR)
        self.gestor = u("Gestor", Papel.GESTOR)
        self.outro_gestor = u("Outro Gestor", Papel.GESTOR)
        session.add_all([self.admin, self.coord, self.gestor, self.outro_gestor])
        await session.flush()
        self.assistente = u("Assist", Papel.ASSISTENTE, gestor_responsavel_id=self.gestor.id)
        session.add(self.assistente)
        await session.flush()
        oid = self.org.id
        self.cliente = await repo.criar_cliente(
            session, organizacao_id=oid, nome=f"Cliente {nome}", apelidos=["Apelido"]
        )
        await repo.atribuir_carteira(
            session,
            organizacao_id=oid,
            cliente_id=self.cliente.id,
            gestor_id=self.gestor.id,
            coordenador_id=self.coord.id,
        )
        [self.conta, self.conta_solta] = await repo.gravar_contas_meta(
            session, organizacao_id=oid, contas=[meta(f"{tel_base}1"), meta(f"{tel_base}2")]
        )
        await repo.vincular_conta(
            session, organizacao_id=oid, conta_id=self.conta.id, cliente_id=self.cliente.id
        )
        return self


@pytest.fixture
async def a(session):
    return await Agencia.criar(session, "A", "551190")


@pytest.fixture
async def b(session):
    return await Agencia.criar(session, "B", "552190")


# --- clientes ---


async def test_busca_cliente_por_nome_ou_apelido(session, a):
    oid = a.org.id
    assert (await repo.cliente_por_nome(session, organizacao_id=oid, nome="cliente a")).id == (
        a.cliente.id
    )
    assert (await repo.cliente_por_nome(session, organizacao_id=oid, nome=" APELIDO ")).id == (
        a.cliente.id
    )
    assert await repo.cliente_por_nome(session, organizacao_id=oid, nome="outro") is None


async def test_ficha_validada(session, a):
    c = await repo.criar_cliente(
        session,
        organizacao_id=a.org.id,
        nome="Com ficha",
        ficha=FichaCliente(oferta="Curso", ticket_medio=Decimal(900), conversao_principal="lead"),
    )
    assert c.ficha == {"oferta": "Curso", "ticket_medio": "900", "conversao_principal": "lead"}
    with pytest.raises(ValidationError):
        FichaCliente(campo_inventado="x")
    with pytest.raises(ValidationError):
        FichaCliente(ticket_medio=Decimal(-1))


async def test_nome_de_cliente_unico_por_organizacao(session, a, b):
    await repo.criar_cliente(session, organizacao_id=b.org.id, nome="Cliente A")  # outra org: ok
    with pytest.raises(IntegrityError):
        await repo.criar_cliente(session, organizacao_id=a.org.id, nome="Cliente A")


# --- carteiras ---


@pytest.mark.parametrize(
    ("gestor", "coord", "erro"),
    [
        ("assistente", "coord", "gestor"),
        ("gestor", "outro_gestor", "coordenador"),
        ("gestor", "gestor", "coordenador"),
    ],
)
async def test_carteira_recusa_papel_errado(session, a, gestor, coord, erro):
    with pytest.raises(repo.ErroCadastro, match=erro):
        await repo.atribuir_carteira(
            session,
            organizacao_id=a.org.id,
            cliente_id=a.cliente.id,
            gestor_id=getattr(a, gestor).id,
            coordenador_id=getattr(a, coord).id,
        )


async def test_admin_pode_ser_gestor_e_coordenador(session, a):
    c = await repo.atribuir_carteira(
        session,
        organizacao_id=a.org.id,
        cliente_id=a.cliente.id,
        gestor_id=a.admin.id,
        coordenador_id=a.admin.id,
    )
    assert c.gestor_id == c.coordenador_id == a.admin.id


async def test_carteira_recusa_usuario_de_outra_organizacao(session, a, b):
    with pytest.raises(repo.ErroCadastro):
        await repo.atribuir_carteira(
            session,
            organizacao_id=a.org.id,
            cliente_id=a.cliente.id,
            gestor_id=b.gestor.id,
            coordenador_id=a.coord.id,
        )


async def test_banco_recusa_carteira_cruzando_organizacoes(session, a, b):
    """Segunda barreira: mesmo pulando o código, a FK composta recusa."""
    cliente = await repo.criar_cliente(session, organizacao_id=a.org.id, nome="Sem carteira")
    session.add(
        Carteira(
            organizacao_id=a.org.id,
            cliente_id=cliente.id,
            gestor_id=b.gestor.id,
            coordenador_id=a.coord.id,
        )
    )
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_banco_recusa_gestor_responsavel_de_outra_organizacao(session, a, b):
    session.add(
        Usuario(
            organizacao_id=a.org.id,
            nome="X",
            papel=Papel.ASSISTENTE,
            gestor_responsavel_id=b.gestor.id,
        )
    )
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_gestor_responsavel_so_para_assistente(session, a):
    session.add(
        Usuario(
            organizacao_id=a.org.id, nome="X", papel=Papel.GESTOR, gestor_responsavel_id=a.gestor.id
        )
    )
    with pytest.raises(IntegrityError):
        await session.flush()


# --- contas ---


async def test_importar_de_novo_nao_duplica_e_preserva_vinculo(session, a):
    await repo.alterar_nivel_autonomia(
        session, usuario=a.coord, conta=a.conta, novo_nivel=2, motivo="teste"
    )
    nova = replace(meta(a.conta.conta_externa_id, situacao="pagamento_pendente"), nome="Nome novo")
    await repo.gravar_contas_meta(session, organizacao_id=a.org.id, contas=[nova])
    todas = await repo.listar_contas(session, organizacao_id=a.org.id)
    assert len(todas) == 2
    conta = await repo.conta_por_externo(
        session,
        organizacao_id=a.org.id,
        plataforma=Plataforma.META,
        conta_externa_id=f"act_{a.conta.conta_externa_id}",
    )
    assert conta.id == a.conta.id
    assert conta.nome == "Nome novo" and conta.status == StatusConta.PAGAMENTO_PENDENTE
    assert conta.cliente_id == a.cliente.id and conta.nivel_autonomia == 2


async def test_conta_nova_entra_sem_cliente_no_nivel_1(session, a):
    soltas = await repo.listar_contas(session, organizacao_id=a.org.id, sem_cliente=True)
    assert [c.id for c in soltas] == [a.conta_solta.id]
    assert a.conta_solta.nivel_autonomia == 1


async def test_vincular_recusa_cliente_de_outra_organizacao(session, a, b):
    with pytest.raises(repo.ErroCadastro):
        await repo.vincular_conta(
            session, organizacao_id=a.org.id, conta_id=a.conta_solta.id, cliente_id=b.cliente.id
        )
    a.conta_solta.cliente_id = b.cliente.id  # pulando o código: o banco recusa
    with pytest.raises(IntegrityError):
        await session.flush()


@pytest.mark.parametrize(
    ("quem", "ve_vinculada", "ve_solta"),
    [
        ("admin", True, True),
        ("coord", True, True),
        ("gestor", True, False),
        ("assistente", True, False),
        ("outro_gestor", False, False),
    ],
)
async def test_contas_visiveis_por_papel(session, a, quem, ve_vinculada, ve_solta):
    ids = {c.id for c in await repo.contas_visiveis(session, getattr(a, quem))}
    assert (a.conta.id in ids) is ve_vinculada
    assert (a.conta_solta.id in ids) is ve_solta


@pytest.mark.parametrize("quem", ["admin", "coord", "gestor", "assistente", "outro_gestor"])
async def test_contas_visiveis_bate_com_a_permissao(session, a, quem):
    usuario = getattr(a, quem)
    visiveis = {c.id for c in await repo.contas_visiveis(session, usuario)}
    for conta in await repo.listar_contas(session, organizacao_id=a.org.id):
        carteira = await repo.carteira_da_conta(session, conta)
        permitido = pode(
            usuario, Acao.CONSULTAR_CONTA, organizacao_id=conta.organizacao_id, carteira=carteira
        )
        assert (conta.id in visiveis) is permitido


# --- regras ---


async def test_regras_versionadas_e_vigentes(session, a):
    with pytest.raises(repo.SemPermissao):
        await repo.salvar_regras(session, usuario=a.gestor, conta=a.conta, limites=LIMITES)
    v1 = await repo.salvar_regras(session, usuario=a.coord, conta=a.conta, limites=LIMITES)
    v2 = await repo.salvar_regras(
        session,
        usuario=a.admin,
        conta=a.conta,
        limites=LIMITES.model_copy(update={"teto_orcamento_diario": Decimal(800)}),
    )
    assert (v1.versao, v2.versao) == (1, 2)
    assert v2.criado_por_id == a.admin.id
    r = await repo.regras_vigentes(session, organizacao_id=a.org.id, conta_id=a.conta.id)
    assert r.teto_orcamento_diario == Decimal(800)
    assert r.gasto_minimo_para_julgar == Decimal(100)  # 2,5 x alvo_cpa
    assert r.nivel_autonomia == 1


async def test_banco_recusa_regra_sem_alvo(session, a):
    session.add(
        RegraConta(
            organizacao_id=a.org.id,
            conta_id=a.conta.id,
            versao=1,
            criado_por_id=a.coord.id,
            metrica_principal="roas",
            alvo_cpa=Decimal(10),
            teto_orcamento_diario=1,
            teto_orcamento_mensal=10,
            aumento_max_24h=Decimal("0.2"),
            reducao_max_24h=Decimal("0.3"),
            gasto_minimo_para_julgar=1,
            multiplo_cpa_fadiga=Decimal(2),
            intervalo_min_entre_ajustes_h=48,
        )
    )
    with pytest.raises(IntegrityError):
        await session.flush()


@pytest.mark.parametrize(
    "dados",
    [
        {"metrica_principal": "cpa"},
        {"metrica_principal": "roas", "alvo_roas": Decimal(3)},  # sem gasto mínimo
        {"metrica_principal": "cpa", "alvo_cpa": 10, "teto_orcamento_mensal": Decimal(1)},
        {"metrica_principal": "cpa", "alvo_cpa": 10, "aumento_max_24h": Decimal("1.5")},
    ],
)
def test_limites_invalidos(dados):
    base = {"teto_orcamento_diario": Decimal(100), "teto_orcamento_mensal": Decimal(3000)}
    with pytest.raises(ValidationError):
        LimitesConta(**(base | dados))


# --- autonomia ---


async def test_mudanca_de_nivel_fica_no_historico(session, a):
    with pytest.raises(repo.SemPermissao):
        await repo.alterar_nivel_autonomia(
            session, usuario=a.gestor, conta=a.conta, novo_nivel=2, motivo="quero"
        )
    h = await repo.alterar_nivel_autonomia(
        session, usuario=a.coord, conta=a.conta, novo_nivel=2, motivo=" 30 dias com 95% "
    )
    assert (h.nivel_anterior, h.nivel_novo, h.alterado_por_id) == (1, 2, a.coord.id)
    assert h.motivo == "30 dias com 95%" and h.criado_em is not None
    assert a.conta.nivel_autonomia == 2
    with pytest.raises(repo.ErroCadastro, match="já está"):
        await repo.alterar_nivel_autonomia(
            session, usuario=a.coord, conta=a.conta, novo_nivel=2, motivo="de novo"
        )
    for nivel, motivo in [(4, "x"), (1, "  ")]:
        with pytest.raises(repo.ErroCadastro):
            await repo.alterar_nivel_autonomia(
                session, usuario=a.coord, conta=a.conta, novo_nivel=nivel, motivo=motivo
            )


async def test_banco_recusa_historico_sem_motivo(session, a):
    session.add(
        HistoricoAutonomia(
            organizacao_id=a.org.id,
            conta_id=a.conta.id,
            nivel_anterior=1,
            nivel_novo=2,
            alterado_por_id=a.coord.id,
            motivo=" ",
        )
    )
    with pytest.raises(IntegrityError):
        await session.flush()


# --- isolamento entre organizações (critério de aceite da etapa 1) ---


async def test_organizacao_nao_le_dados_de_outra(session, a, b):
    await repo.salvar_regras(session, usuario=a.coord, conta=a.conta, limites=LIMITES)
    ob = b.org.id

    assert {c.id for c in await repo.listar_clientes(session, organizacao_id=ob)} == {b.cliente.id}
    assert await repo.cliente_por_nome(session, organizacao_id=ob, nome="Cliente A") is None
    assert (
        await repo.carteira_do_cliente(session, organizacao_id=ob, cliente_id=a.cliente.id) is None
    )
    assert await repo.conta_por_id(session, organizacao_id=ob, conta_id=a.conta.id) is None
    assert (
        await repo.conta_por_externo(
            session,
            organizacao_id=ob,
            plataforma=Plataforma.META,
            conta_externa_id=a.conta.conta_externa_id,
        )
        is None
    )
    assert await repo.regras_vigentes(session, organizacao_id=ob, conta_id=a.conta.id) is None
    contas_b = {c.id for c in await repo.listar_contas(session, organizacao_id=ob)}
    assert contas_b == {b.conta.id, b.conta_solta.id}

    for quem in ("admin", "coord", "gestor", "assistente"):
        visiveis = {c.id for c in await repo.contas_visiveis(session, getattr(b, quem))}
        assert visiveis.isdisjoint({a.conta.id, a.conta_solta.id})

    # Nem o admin da B mexe na conta da A.
    with pytest.raises(repo.SemPermissao):
        await repo.salvar_regras(session, usuario=b.admin, conta=a.conta, limites=LIMITES)
    with pytest.raises(repo.SemPermissao):
        await repo.alterar_nivel_autonomia(
            session, usuario=b.admin, conta=a.conta, novo_nivel=2, motivo="invasão"
        )
    with pytest.raises(repo.ErroCadastro):
        await repo.vincular_conta(
            session, organizacao_id=ob, conta_id=a.conta.id, cliente_id=b.cliente.id
        )


async def test_mesma_conta_externa_em_duas_organizacoes(session, a, b):
    """Um cliente que trocou de agência: cada organização tem a própria linha."""
    [c] = await repo.gravar_contas_meta(
        session, organizacao_id=b.org.id, contas=[meta(a.conta.conta_externa_id)]
    )
    assert c.id != a.conta.id and c.organizacao_id == b.org.id
    assert isinstance(c, ContaAnuncio)
