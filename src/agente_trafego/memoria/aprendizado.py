"""Ciclo de aprendizado com o gestor (ARQUITETURA.md, seção 10.4). Python puro.

1. `restricoes_vigentes`: transforma proteções válidas e discordâncias recentes em
   `RestricaoGestor`, que o motor respeita na hora.
2. `propor_ajustes`: quando o gestor discorda do mesmo tipo de sugestão várias vezes
   numa conta, propõe mudar a regra que gera aquela sugestão. Nunca aplica: a regra só
   muda quando o gestor confirma (scripts/ensinar.py aceitar-ajuste), com versão e motivo.

Recebe objetos com os atributos dos modelos (`FatoCliente`, `OpiniaoGestor`), para poder
ser testado sem banco.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from agente_trafego.decisao.regras import LimitesConta
from agente_trafego.decisao.tipos import RestricaoGestor

DIAS_SILENCIO = 7  # discordância vale por 7 dias no mesmo objeto
DIAS_PADRAO = 30  # janela para ver padrão de discordância
DISCORDANCIAS_PARA_PROPOR = 3


@dataclass(frozen=True)
class AjusteProposto:
    campo: str
    valor_atual: Any
    valor_novo: Any
    tipo_sugestao: str
    explicacao: str
    motivos_do_gestor: list[str] = field(default_factory=list)


def _vale(valido_ate: datetime | None, agora: datetime) -> bool:
    return valido_ate is None or valido_ate > agora


def restricoes_vigentes(fatos, opinioes, agora: datetime) -> tuple[RestricaoGestor, ...]:
    out = []
    for f in fatos:
        tipo = getattr(f.tipo, "value", f.tipo)
        if f.ativo and tipo == "protecao" and f.objeto_externo_id and _vale(f.valido_ate, agora):
            out.append(RestricaoGestor(f.objeto_externo_id, f.texto))
    limite = agora - timedelta(days=DIAS_SILENCIO)
    for o in opinioes:
        decisao = getattr(o.decisao, "value", o.decisao)
        if decisao == "discorda" and o.objeto_externo_id and o.criado_em >= limite:
            out.append(RestricaoGestor(o.objeto_externo_id, o.motivo, o.tipo_sugestao))
    return tuple(out)


def _ajuste(tipo: str, limites: LimitesConta) -> tuple[str, Any, Any, str] | None:
    """(campo, atual, novo, explicação) para cada tipo de sugestão recusada."""
    if tipo == "pausar":
        atual = limites.gasto_minimo_para_julgar
        return ("gasto_minimo_para_julgar", atual, (atual * Decimal("1.5")).quantize(Decimal("0.01")),
                "esperar 50% mais gasto antes de julgar um anúncio perdedor")  # fmt: skip
    if tipo == "aumentar_orcamento":
        atual = limites.aumento_max_24h
        novo = max(Decimal("0.05"), (atual / 2).quantize(Decimal("0.01")))
        if novo >= atual:
            return None
        return ("aumento_max_24h", atual, novo, "aumentar verba em passos menores")
    if tipo == "reduzir_orcamento":
        atual = limites.tolerancia_acima_alvo
        novo = min(Decimal("0.50"), atual + Decimal("0.10"))
        if novo <= atual:
            return None
        return ("tolerancia_acima_alvo", atual, novo,
                f"só sugerir corte de verba quando a conta passar {novo:.0%} do alvo")  # fmt: skip
    if tipo == "pedido_criativo":
        atual = limites.multiplo_cpa_fadiga
        novo = min(Decimal("4.0"), atual + Decimal("0.5"))
        if novo <= atual:
            return None
        motivo = f"só apontar criativo cansado quando o custo chegar a {novo}x o histórico"
        return ("multiplo_cpa_fadiga", atual, novo, motivo)
    return None


def propor_ajustes(
    opinioes, limites: LimitesConta, agora: datetime, *, desde: datetime | None = None
) -> list[AjusteProposto]:
    """Ajustes de regra sugeridos pelas discordâncias dos últimos 30 dias.

    `desde` é quando a regra vigente foi criada: discordâncias anteriores a ela já foram
    consideradas (ou a regra mudou por outro motivo) e não contam de novo.
    """
    inicio = agora - timedelta(days=DIAS_PADRAO)
    if desde is not None and desde > inicio:
        inicio = desde
    por_tipo: dict[str, list] = defaultdict(list)
    for o in opinioes:
        if getattr(o.decisao, "value", o.decisao) == "discorda" and o.criado_em >= inicio:
            por_tipo[o.tipo_sugestao].append(o)
    out = []
    for tipo, lista in sorted(por_tipo.items()):
        if len(lista) < DISCORDANCIAS_PARA_PROPOR:
            continue
        ajuste = _ajuste(tipo, limites)
        if ajuste is None:
            continue
        campo, atual, novo, explicacao = ajuste
        motivos = [o.motivo for o in sorted(lista, key=lambda o: o.criado_em)]
        out.append(AjusteProposto(campo, atual, novo, tipo,
                                  f"Você discordou {len(lista)} vezes de '{tipo}' nesta conta "
                                  f"nos últimos {DIAS_PADRAO} dias. Proposta: {explicacao}.",
                                  motivos))  # fmt: skip
    return out


def aplicar(limites: LimitesConta, ajuste: AjusteProposto) -> LimitesConta:
    """Limites com o ajuste aplicado (validados de novo). Só chamar com confirmação do gestor."""
    dados = {k: getattr(limites, k) for k in LimitesConta.model_fields}
    dados[ajuste.campo] = ajuste.valor_novo
    return LimitesConta(**dados)
