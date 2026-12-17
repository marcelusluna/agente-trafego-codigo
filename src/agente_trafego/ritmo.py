"""Ritmo do mês: quanto a conta já gastou, para onde o gasto vai e se a meta fecha.

Funções puras sobre as linhas diárias da conta. A projeção soma o que já foi gasto no mês
(até ontem) com a média dos últimos 7 dias vezes os dias que faltam, contando hoje. É a
conta que um gestor faz de cabeça, com os números certos.
"""

import calendar
import math
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from agente_trafego.decisao.metricas import Totais, agregar, janela
from agente_trafego.decisao.tipos import DadosConta, Objeto, Tipo
from agente_trafego.grafos.comando.numeros import inteiro, reais

ZERO = Decimal(0)


@dataclass(frozen=True)
class RitmoMes:
    hoje: date
    verba: Decimal | None
    meta: int | None
    gasto: Decimal  # do dia 1 até ontem
    resultados: Decimal
    media7: Decimal  # gasto médio por dia nos últimos 7 dias
    resultados7: Decimal  # resultados médios por dia nos últimos 7 dias

    @property
    def dias_mes(self) -> int:
        return calendar.monthrange(self.hoje.year, self.hoje.month)[1]

    @property
    def dias_passados(self) -> int:
        return self.hoje.day - 1

    @property
    def restantes(self) -> int:
        """Dias que faltam, contando hoje."""
        return self.dias_mes - self.dias_passados

    @property
    def projecao(self) -> Decimal:
        return self.gasto + self.media7 * self.restantes

    @property
    def projecao_resultados(self) -> Decimal:
        return self.resultados + self.resultados7 * self.restantes

    def dia_estouro(self) -> date | None:
        """Dia em que o gasto passa da verba, no ritmo atual."""
        if not self.verba or self.media7 <= 0 or self.projecao <= self.verba:
            return None
        falta = self.verba - self.gasto
        if falta <= 0:
            return self.hoje
        return self.hoje + timedelta(days=math.ceil(falta / self.media7) - 1)

    def texto(self, nome: str) -> str:
        """Bloco para o copiloto (entra junto dos números da conta)."""
        linhas = [f"RITMO DO MÊS ({nome}) · dia {self.dias_passados} de {self.dias_mes}"]
        linhas.append(f"- gasto no mês até ontem: {reais(self.gasto)}; média dos últimos 7 "
                      f"dias: {reais(self.media7)} por dia")  # fmt: skip
        if self.verba:
            dif = self.projecao - self.verba
            linhas.append(f"- verba do mês: {reais(self.verba)}; projeção no ritmo atual: "
                          f"{reais(self.projecao)} ({'acima' if dif > 0 else 'abaixo'} em "
                          f"{reais(abs(dif))})")  # fmt: skip
            d = self.dia_estouro()
            if d:
                linhas.append(f"- no ritmo atual a verba acaba no dia {d:%d/%m}")
        else:
            linhas.append("- verba do mês: não cadastrada")
        if self.meta:
            linhas.append(f"- meta de resultados do mês: {inteiro(self.meta)}; feitos até "
                          f"ontem: {inteiro(_int(self.resultados))}; projeção: "
                          f"{inteiro(_int(self.projecao_resultados))}")  # fmt: skip
        return "\n".join(linhas)


def _int(x: Decimal) -> int:
    return int(x.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def calcular(dados: DadosConta, verba: Decimal | None, meta: int | None) -> RitmoMes:
    hoje = dados.hoje
    inicio, ontem = hoje.replace(day=1), hoje - timedelta(days=1)
    mes = agregar(dados.dias, inicio, ontem).get("conta", Totais()) if ontem >= inicio else Totais()
    ult7 = agregar(dados.dias, *janela(hoje, 7)).get("conta", Totais())
    return RitmoMes(hoje=hoje, verba=verba, meta=meta, gasto=mes.gasto,
                    resultados=mes.conversoes, media7=ult7.gasto / 7,
                    resultados7=ult7.conversoes / 7)  # fmt: skip


def conjuntos_por_custo(dados: DadosConta) -> list[tuple[Objeto, Decimal, Decimal | None]]:
    """Conjuntos ativos que gastaram nos últimos 7 dias: (conjunto, gasto, custo por
    resultado ou None sem resultado), do mais barato para o mais caro."""
    tot = agregar(dados.dias, *janela(dados.hoje, 7), nivel=Tipo.CONJUNTO)
    saida = []
    for o in dados.objetos:
        t = tot.get(o.id)
        if o.tipo != Tipo.CONJUNTO or not o.ativo or t is None or t.gasto <= 0:
            continue
        saida.append((o, t.gasto, t.gasto / t.conversoes if t.conversoes else None))
    infinito = Decimal("1e12")
    return sorted(saida, key=lambda x: x[2] if x[2] is not None else infinito)
