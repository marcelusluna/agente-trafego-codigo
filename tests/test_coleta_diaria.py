"""Coleta diária: contas novas, conta compartilhada, token vencido, erro isolado e quebras
só às segundas."""

import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from test_meta_conexao import conta
from test_onboarding import MetaComColeta, WhatsAppFalso

from agente_trafego import onboarding
from agente_trafego.db.models import (
    Conexao,
    ContaAnuncio,
    DirecaoMensagem,
    MensagemWhatsApp,
    MetricaDiaria,
    StatusConexao,
)
from agente_trafego.integracoes.meta.cliente import ErroMeta
from agente_trafego.integracoes.meta.conexao import conectar_meta
from agente_trafego.rotina.coleta import coleta_diaria
from agente_trafego.seguranca.cripto import CifradorLocal

TERCA = datetime(2026, 12, 15, 9, tzinfo=UTC)
SEGUNDA = datetime(2026, 12, 14, 9, tzinfo=UTC)


class MetaDiaria(MetaComColeta):
    def __init__(self, contas, falhar=()):
        super().__init__(contas=contas)
        self.falhar, self.quebras_pedidas, self.estruturas = set(falhar), [], []

    async def estrutura(self, conta_id):
        self.estruturas.append(conta_id)
        if conta_id in self.falhar:
            raise ErroMeta("erro temporário", codigo=2, transitorio=True)
        return await super().estrutura(conta_id)

    async def quebras(self, conta_id, *a):
        self.quebras_pedidas.append(conta_id)
        return []


@pytest.fixture
def cifrador():
    return CifradorLocal(os.urandom(32))


def ativas(*ns):
    return [replace(conta(n), situacao="ativa") for n in ns]


async def _conectar(session, cifrador, meta, telefone, nome):
    usuario, _ = await onboarding.criar_espaco(session, telefone, nome)
    await conectar_meta(session, usuario=usuario, token=f"EAA{telefone}", cifrador=cifrador,
                        fabrica_meta=meta)  # fmt: skip
    await session.flush()
    return usuario


async def _rodar(session, cifrador, meta, agora=TERCA, wa=None):
    wa = wa or WhatsAppFalso()
    r = await coleta_diaria(session, cifrador=cifrador, fabrica=meta, whatsapp=wa,
                            agora=agora, pausa=0)  # fmt: skip
    return r, wa


async def test_coleta_cada_conta_e_quebras_so_na_segunda(session, cifrador):
    meta = MetaDiaria(ativas(1, 2))
    await _conectar(session, cifrador, meta, "5527900000001", "Ana Lima")
    r, _ = await _rodar(session, cifrador, meta)
    assert r.contas_coletadas == 2 and r.contas_com_erro == 0 and meta.quebras_pedidas == []
    assert await session.scalar(select(func.count()).select_from(MetricaDiaria)) == 2
    r, _ = await _rodar(session, cifrador, meta, agora=SEGUNDA)
    assert sorted(meta.quebras_pedidas) == ["1", "2"]


async def test_erro_numa_conta_nao_derruba_as_outras(session, cifrador):
    meta = MetaDiaria(ativas(1, 2, 3), falhar={"2"})
    await _conectar(session, cifrador, meta, "5527900000002", "Bia Melo")
    r, _ = await _rodar(session, cifrador, meta)
    assert r.contas_coletadas == 2 and r.contas_com_erro == 1 and r.erros == ["2: ErroMeta"]
    assert not r.alarme


async def test_conta_nova_coletada_com_30_dias_e_avisada_na_janela(session, cifrador):
    meta = MetaDiaria(ativas(1))
    usuario = await _conectar(session, cifrador, meta, "5527900000003", "Caio Reis")
    session.add(MensagemWhatsApp(organizacao_id=usuario.organizacao_id, usuario_id=usuario.id,
                                 wa_message_id="in1", direcao=DirecaoMensagem.ENTRADA,
                                 tipo="text", conteudo="oi"))  # fmt: skip
    await session.flush()
    meta.contas = ativas(1, 2)
    agora = datetime.now(UTC)
    r, wa = await _rodar(session, cifrador, meta, agora=agora)
    assert r.contas_novas == 1 and r.avisos_enviados == 1
    assert "Apareceu conta nova pra você: Conta 2" in wa.enviadas[0][1]
    assert "2" in meta.quebras_pedidas  # conta nova ganha o pacote completo


async def test_conta_nova_fora_da_janela_entra_em_silencio(session, cifrador):
    meta = MetaDiaria(ativas(1))
    await _conectar(session, cifrador, meta, "5527900000004", "Duda Paz")
    meta.contas = ativas(1, 2)
    r, wa = await _rodar(session, cifrador, meta)
    assert r.contas_novas == 1 and r.avisos_enviados == 0 and wa.enviadas == []


async def test_conta_compartilhada_coletada_uma_vez(session, cifrador):
    meta = MetaDiaria(ativas(1))
    u1 = await _conectar(session, cifrador, meta, "5527900000005", "Eva Luz")
    # um segundo gestor, na mesma agência, enxerga a mesma conta
    u2, _ = await onboarding.criar_espaco(session, "5527900000006", "Fabio Sol")
    u2.organizacao_id = u1.organizacao_id
    await session.flush()
    await conectar_meta(session, usuario=u2, token="EAAoutro", cifrador=cifrador,
                        fabrica_meta=meta)  # fmt: skip
    await session.flush()
    meta.estruturas.clear()
    r, _ = await _rodar(session, cifrador, meta)
    assert meta.estruturas == ["1"] and r.contas_coletadas == 1
    assert await session.scalar(select(func.count()).select_from(ContaAnuncio)) >= 1


async def test_token_vencido_marca_expirada_e_nao_coleta(session, cifrador):
    meta = MetaDiaria(ativas(1))
    await _conectar(session, cifrador, meta, "5527900000007", "Gil Rocha")
    meta.erro = ErroMeta("token vencido", codigo=190)
    r, _ = await _rodar(session, cifrador, meta)
    assert r.conexoes_expiradas == 1 and r.contas_coletadas == 0
    assert await session.scalar(select(Conexao.status)) == StatusConexao.EXPIRADA


def test_alarme_quando_mais_da_metade_falha():
    from agente_trafego.rotina.coleta import ResultadoColeta

    assert ResultadoColeta(contas_coletadas=1, contas_com_erro=2).alarme
    assert not ResultadoColeta(contas_coletadas=2, contas_com_erro=2).alarme
    assert timedelta  # usado nos fixtures de datas
