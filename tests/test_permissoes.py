"""Tabela completa da seção 4.3: todo papel x toda ação, dentro e fora da carteira."""

import uuid
from dataclasses import dataclass

import pytest

from agente_trafego.db.models import Papel, StatusUsuario
from agente_trafego.seguranca.permissoes import Acao, na_carteira, pode

ORG = uuid.uuid4()
OUTRA_ORG = uuid.uuid4()


@dataclass
class U:
    papel: Papel
    id: uuid.UUID
    organizacao_id: uuid.UUID = ORG
    status: StatusUsuario = StatusUsuario.ATIVO
    gestor_responsavel_id: uuid.UUID | None = None


@dataclass
class C:
    gestor_id: uuid.UUID
    coordenador_id: uuid.UUID
    organizacao_id: uuid.UUID = ORG


def cenario(papel: Papel, dentro: bool):
    """Usuário do papel e uma carteira que é (ou não) dele."""
    eu = uuid.uuid4()
    gestor_da_carteira = uuid.uuid4()
    if papel == Papel.ASSISTENTE:
        u = U(papel, eu, gestor_responsavel_id=gestor_da_carteira if dentro else uuid.uuid4())
        return u, C(gestor_da_carteira, uuid.uuid4())
    u = U(papel, eu)
    if not dentro:
        return u, C(gestor_da_carteira, uuid.uuid4())
    if papel == Papel.COORDENADOR:
        return u, C(gestor_da_carteira, eu)
    return u, C(eu, uuid.uuid4())  # gestor ou admin como gestor responsável


A, G, CO, AD = Papel.ASSISTENTE, Papel.GESTOR, Papel.COORDENADOR, Papel.ADMIN
# (ação) -> {papel: (na própria carteira, fora dela)}
TABELA = {
    Acao.CONSULTAR_CONTA: {A: (1, 0), G: (1, 0), CO: (1, 1), AD: (1, 1)},
    Acao.APROVAR_PROPOSTA: {A: (0, 0), G: (1, 0), CO: (1, 0), AD: (1, 0)},
    Acao.APROVAR_PROPOSTA_ESCALADA: {A: (0, 0), G: (0, 0), CO: (1, 1), AD: (1, 1)},
    Acao.EXECUTAR_ORCAMENTO: {A: (0, 0), G: (1, 0), CO: (1, 1), AD: (1, 1)},
    Acao.ALTERAR_REGRAS: {A: (0, 0), G: (0, 0), CO: (1, 1), AD: (1, 1)},
    Acao.GERENCIAR_ORGANIZACAO: {A: (0, 0), G: (0, 0), CO: (0, 0), AD: (1, 1)},
}
CASOS = [
    (acao, papel, dentro, bool(esperado[0 if dentro else 1]))
    for acao, papeis in TABELA.items()
    for papel, esperado in papeis.items()
    for dentro in (True, False)
]


def test_tabela_cobre_todas_as_acoes_e_papeis():
    assert set(TABELA) == set(Acao)
    assert all(set(p) == set(Papel) for p in TABELA.values())


@pytest.mark.parametrize(("acao", "papel", "dentro", "esperado"), CASOS)
def test_tabela_da_secao_4_3(acao, papel, dentro, esperado):
    u, carteira = cenario(papel, dentro)
    assert pode(u, acao, organizacao_id=ORG, carteira=carteira) is esperado


@pytest.mark.parametrize("acao", list(Acao))
@pytest.mark.parametrize("papel", list(Papel))
def test_nada_vale_em_outra_organizacao(acao, papel):
    u, carteira = cenario(papel, True)
    carteira.organizacao_id = OUTRA_ORG
    assert not pode(u, acao, organizacao_id=OUTRA_ORG, carteira=carteira)


@pytest.mark.parametrize("acao", list(Acao))
@pytest.mark.parametrize("papel", list(Papel))
def test_usuario_inativo_nao_pode_nada(acao, papel):
    u, carteira = cenario(papel, True)
    u.status = StatusUsuario.INATIVO
    assert not pode(u, acao, organizacao_id=ORG, carteira=carteira)


def test_conta_sem_carteira_so_supervisao_enxerga():
    for papel, esperado in [(A, False), (G, False), (CO, True), (AD, True)]:
        u = U(papel, uuid.uuid4())
        assert pode(u, Acao.CONSULTAR_CONTA, organizacao_id=ORG, carteira=None) is esperado


def test_carteira_de_outra_organizacao_nao_conta_como_propria():
    u = U(G, uuid.uuid4())
    assert not na_carteira(u, C(u.id, uuid.uuid4(), organizacao_id=OUTRA_ORG))
