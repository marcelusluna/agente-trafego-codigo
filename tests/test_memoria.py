from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from test_contas import LIMITES, Agencia

from agente_trafego.db import anuncios as repo_anuncios
from agente_trafego.db import contas as repo
from agente_trafego.db import memoria as mem
from agente_trafego.db.leitura_decisao import montar_dados
from agente_trafego.db.models import DecisaoGestor, RegraConta, TipoFato
from agente_trafego.integracoes import base
from agente_trafego.memoria.aprendizado import aplicar, propor_ajustes

AGORA = datetime(2026, 12, 10, 15, tzinfo=UTC)
T = base.TipoObjeto


@pytest.fixture
async def a(session):
    ag = await Agencia.criar(session, "M", "553190")
    await repo_anuncios.gravar_objetos(session, ag.conta, [
        base.ObjetoAnuncioDados(T.CAMPANHA, "c1", None, "Campanha", "active"),
        base.ObjetoAnuncioDados(T.CONJUNTO, "s1", "c1", "Conjunto", "active", Decimal(30)),
        base.ObjetoAnuncioDados(T.ANUNCIO, "a1", "s1", "Anúncio", "active"),
    ])  # fmt: skip
    return ag


@pytest.fixture
async def b(session):
    return await Agencia.criar(session, "N", "554190")


async def test_ensinamentos_validade_escopo_e_remocao(session, a):
    kw = {"usuario": a.gestor, "conta": a.conta}
    protecao = await mem.registrar_fato(session, **kw, tipo=TipoFato.PROTECAO, texto="ad novo",
                                        objeto_externo_id=" a1 ",
                                        valido_ate=AGORA + timedelta(days=5))  # fmt: skip
    await mem.registrar_fato(session, **kw, tipo=TipoFato.CONTEXTO, texto="promo acabou",
                             valido_ate=AGORA - timedelta(days=1))  # fmt: skip
    do_cliente = await mem.registrar_fato(session, **kw, tipo=TipoFato.PREFERENCIA,
                                          texto="tom informal", do_cliente=True)  # fmt: skip
    vigentes = await mem.fatos_vigentes(session, a.conta, AGORA)
    assert {f.texto for f in vigentes} == {"ad novo", "tom informal"}
    assert protecao.objeto_externo_id == "a1" and do_cliente.conta_id is None

    novo = await mem.registrar_fato(session, **kw, tipo=TipoFato.PREFERENCIA, texto="tom formal",
                                    do_cliente=True, substitui_id=do_cliente.id)  # fmt: skip
    assert not do_cliente.ativo and novo.substitui_id == do_cliente.id
    await mem.desativar_fato(session, **kw, fato_id=protecao.id)
    assert {f.texto for f in await mem.fatos_vigentes(session, a.conta, AGORA)} == {"tom formal"}


async def test_validacoes_e_permissoes(session, a, b):
    kw = {"usuario": a.gestor, "conta": a.conta}
    with pytest.raises(repo.ErroCadastro, match="não achei"):
        await mem.registrar_fato(session, **kw, tipo=TipoFato.PROTECAO, texto="x",
                                 objeto_externo_id="zz")  # fmt: skip
    with pytest.raises(repo.ErroCadastro, match="qual campanha"):
        await mem.registrar_fato(session, **kw, tipo=TipoFato.PROTECAO, texto="x")
    with pytest.raises(repo.ErroCadastro, match="texto"):
        await mem.registrar_fato(session, **kw, tipo=TipoFato.CONTEXTO, texto="  ")
    with pytest.raises(repo.ErroCadastro, match="vinculada"):
        await mem.registrar_fato(session, usuario=a.admin, conta=a.conta_solta,
                                 tipo=TipoFato.CONTEXTO, texto="x", do_cliente=True)  # fmt: skip
    with pytest.raises(repo.ErroCadastro, match="motivo"):
        await mem.registrar_opiniao(session, **kw, tipo_sugestao="pausar",
                                    decisao=DecisaoGestor.DISCORDA, motivo=" ")  # fmt: skip
    with pytest.raises(repo.ErroCadastro, match="maior que zero"):
        await mem.registrar_venda(session, **kw, quantidade=0, data=date(2026, 12, 9))
    with pytest.raises(repo.ErroCadastro, match="negativo"):
        await mem.registrar_venda(session, **kw, quantidade=1, valor=Decimal(-1),
                                  data=date(2026, 12, 9))  # fmt: skip
    # Outro gestor da mesma agência e gente de outra organização não ensinam nesta conta.
    for intruso in (a.outro_gestor, b.admin):
        with pytest.raises(repo.SemPermissao):
            await mem.registrar_fato(session, usuario=intruso, conta=a.conta,
                                     tipo=TipoFato.CONTEXTO, texto="x")  # fmt: skip
    fato = await mem.registrar_fato(session, **kw, tipo=TipoFato.CONTEXTO, texto="ok")
    with pytest.raises(repo.ErroCadastro, match="não encontrado"):
        await mem.desativar_fato(session, usuario=b.admin, conta=b.conta, fato_id=fato.id)


async def test_vendas_no_periodo(session, a):
    kw = {"usuario": a.gestor, "conta": a.conta}
    await mem.registrar_venda(session, **kw, quantidade=3, valor=Decimal(450),
                              data=date(2026, 12, 8), campanha_externo_id="c1")  # fmt: skip
    await mem.registrar_venda(session, **kw, quantidade=1, data=date(2026, 11, 1))
    vendas = await mem.vendas_no_periodo(session, a.conta, date(2026, 12, 1), date(2026, 12, 9))
    assert [(v.quantidade, v.valor) for v in vendas] == [(3, Decimal(450))]


async def test_motor_recebe_o_que_o_gestor_pediu(session, a):
    kw = {"usuario": a.gestor, "conta": a.conta}
    await mem.registrar_fato(session, **kw, tipo=TipoFato.PROTECAO, texto="ad novo",
                             objeto_externo_id="a1")  # fmt: skip
    await mem.registrar_opiniao(session, **kw, tipo_sugestao="reduzir_orcamento",
                                decisao=DecisaoGestor.DISCORDA, motivo="sazonal",
                                objeto_externo_id="s1")  # fmt: skip
    dados, _ = await montar_dados(session, a.conta, agora=datetime.now(UTC))
    assert {(r.objeto_id, r.tipo_acao) for r in dados.restricoes} == {
        ("a1", None), ("s1", "reduzir_orcamento")}  # fmt: skip


async def test_nenhuma_regra_muda_sem_o_gestor_confirmar(session, a):
    async def versoes():
        return await session.scalar(
            select(func.count()).select_from(RegraConta).where(RegraConta.conta_id == a.conta.id)
        )

    await repo.salvar_regras(session, usuario=a.admin, conta=a.conta, limites=LIMITES)
    for n in range(4):
        await mem.registrar_opiniao(session, usuario=a.gestor, conta=a.conta,
                                    tipo_sugestao="pausar", decisao=DecisaoGestor.DISCORDA,
                                    motivo=f"cedo demais {n}")  # fmt: skip
    agora = datetime.now(UTC) + timedelta(seconds=1)
    opinioes = await mem.opinioes_desde(session, a.conta, agora - timedelta(days=30))
    vigente = await repo.versao_vigente(session, organizacao_id=a.org.id, conta_id=a.conta.id)
    [aj] = propor_ajustes(opinioes, LIMITES, agora)
    assert await versoes() == 1  # registrar opiniões e propor ajuste não muda nada

    # Só a confirmação grava, com versão nova e motivo.
    nova = await repo.salvar_regras(session, usuario=a.admin, conta=a.conta,
                                    limites=aplicar(LIMITES, aj), motivo=aj.explicacao)  # fmt: skip
    assert await versoes() == 2 and nova.versao == vigente.versao + 1
    assert nova.motivo.startswith("Você discordou 4 vezes")
    assert nova.gasto_minimo_para_julgar == Decimal(150)
    regras = await repo.regras_vigentes(session, organizacao_id=a.org.id, conta_id=a.conta.id)
    assert regras.gasto_minimo_para_julgar == Decimal(150) and regras.tolerancia_acima_alvo == 0
