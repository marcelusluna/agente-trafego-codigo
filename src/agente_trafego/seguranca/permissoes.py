"""Permissões por papel (ARQUITETURA.md, seção 4.3).

Função pura: recebe quem quer agir, a ação e o alvo, e responde se pode. Não consulta o
banco; quem chama carrega o usuário e a carteira do cliente da conta.

A tabela é aplicada ao pé da letra:

| Ação                                    | assistente | gestor | coordenador | admin |
|-----------------------------------------|------------|--------|-------------|-------|
| Consultar contas da própria carteira    | sim        | sim    | sim         | sim   |
| Consultar qualquer conta da organização | não        | não    | sim         | sim   |
| Aprovar propostas da própria carteira   | não        | sim    | sim         | sim   |
| Aprovar propostas escaladas             | não        | não    | sim         | sim   |
| Executar comandos de orçamento          | não        | sim    | sim         | sim   |
| Alterar regras e autonomia de uma conta | não        | não    | sim         | sim   |
| Conectar plataformas e gerenciar usuários | não      | não    | não         | sim   |

Leituras que a tabela deixa implícitas:
1. "Própria carteira" é a carteira em que a pessoa é gestor ou coordenador. O assistente
   usa a carteira do gestor responsável dele (`gestor_responsavel_id`).
2. Executar orçamento só vale em conta que a pessoa pode consultar: o gestor executa na
   própria carteira; coordenador e admin, em qualquer conta da organização.
3. Usuário inativo não pode nada, e nada vale fora da organização do usuário.
"""

import enum
import uuid
from typing import Protocol

from agente_trafego.db.models.usuario import Papel, StatusUsuario


class Acao(enum.StrEnum):
    CONSULTAR_CONTA = "consultar_conta"
    APROVAR_PROPOSTA = "aprovar_proposta"
    APROVAR_PROPOSTA_ESCALADA = "aprovar_proposta_escalada"
    EXECUTAR_ORCAMENTO = "executar_orcamento"
    ALTERAR_REGRAS = "alterar_regras"
    GERENCIAR_ORGANIZACAO = "gerenciar_organizacao"


class Ator(Protocol):
    id: uuid.UUID
    organizacao_id: uuid.UUID
    papel: Papel
    status: StatusUsuario
    gestor_responsavel_id: uuid.UUID | None


class CarteiraAlvo(Protocol):
    organizacao_id: uuid.UUID
    gestor_id: uuid.UUID
    coordenador_id: uuid.UUID


SUPERVISAO = {Papel.COORDENADOR, Papel.ADMIN}


def na_carteira(ator: Ator, carteira: CarteiraAlvo | None) -> bool:
    """A carteira é da pessoa (gestor ou coordenador dela, ou assistente do gestor)."""
    if carteira is None or carteira.organizacao_id != ator.organizacao_id:
        return False
    if ator.id in (carteira.gestor_id, carteira.coordenador_id):
        return True
    return ator.papel == Papel.ASSISTENTE and ator.gestor_responsavel_id == carteira.gestor_id


def pode(
    ator: Ator,
    acao: Acao,
    *,
    organizacao_id: uuid.UUID,
    carteira: CarteiraAlvo | None = None,
) -> bool:
    """Diz se `ator` pode fazer `acao` em um alvo da organização `organizacao_id`.

    `carteira` é a carteira do cliente da conta alvo (None se a conta não tem cliente ou
    se a ação não é sobre uma conta).
    """
    if ator.status != StatusUsuario.ATIVO or ator.organizacao_id != organizacao_id:
        return False
    papel = ator.papel
    match acao:
        case Acao.GERENCIAR_ORGANIZACAO:
            return papel == Papel.ADMIN
        case Acao.ALTERAR_REGRAS | Acao.APROVAR_PROPOSTA_ESCALADA:
            return papel in SUPERVISAO
        case Acao.CONSULTAR_CONTA:
            return papel in SUPERVISAO or na_carteira(ator, carteira)
        case Acao.APROVAR_PROPOSTA:
            return papel != Papel.ASSISTENTE and na_carteira(ator, carteira)
        case Acao.EXECUTAR_ORCAMENTO:
            if papel == Papel.ASSISTENTE:
                return False
            return papel in SUPERVISAO or na_carteira(ator, carteira)
    return False  # ação desconhecida nunca é permitida
