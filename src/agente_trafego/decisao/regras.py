"""Parâmetros numéricos de cada conta (ARQUITETURA.md, seção 8.2).

`LimitesConta` é o que fica versionado em `regras_conta`. `RegrasConta` é o que o motor
de decisão recebe: os limites mais o nível de autonomia, que mora em `contas_anuncio`.
Python puro, sem banco e sem rede.
"""

from decimal import Decimal
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

FATOR_GASTO_MINIMO = Decimal("2.5")  # gasto mínimo para julgar = 2,5 x alvo_cpa


class LimitesConta(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    metrica_principal: Literal["cpa", "roas"]
    alvo_cpa: Decimal | None = Field(default=None, gt=0)
    alvo_roas: Decimal | None = Field(default=None, gt=0)
    teto_orcamento_diario: Decimal = Field(gt=0)
    teto_orcamento_mensal: Decimal = Field(gt=0)
    aumento_max_24h: Decimal = Field(default=Decimal("0.20"), gt=0, le=1)
    reducao_max_24h: Decimal = Field(default=Decimal("0.30"), gt=0, le=1)
    # Sem valor, vale 2,5 x alvo_cpa. Contas por ROAS sem alvo_cpa precisam informar.
    gasto_minimo_para_julgar: Decimal | None = Field(default=None, gt=0)
    # Cansaço de criativo pelo critério da Meta: custo por resultado dos últimos 3 dias
    # este múltiplo (ou mais) do custo do próprio anúncio nos 14 dias anteriores.
    multiplo_cpa_fadiga: Decimal = Field(default=Decimal("2.0"), gt=1, le=10)
    intervalo_min_entre_ajustes_h: int = Field(default=48, ge=0)
    # Ação da plataforma que conta como conversão (ex.: "lead", "omni_purchase",
    # "onsite_conversion.messaging_conversation_started_7d"). Sem valor, o motor usa a
    # mais frequente da conta nos últimos 30 dias e avisa. Substitui a ficha do cliente
    # até a etapa 5.
    evento_conversao: str | None = Field(default=None, min_length=1, max_length=100)
    # Quanto a conta pode ficar acima do alvo (3 dias seguidos) antes de o motor sugerir
    # corte de verba: 0,20 = só corta acima de 20%. Ajustável pelo ciclo de aprendizado.
    tolerancia_acima_alvo: Decimal = Field(default=Decimal(0), ge=0, le=1)

    @model_validator(mode="after")
    def _coerencia(self) -> Self:
        if self.metrica_principal == "cpa" and self.alvo_cpa is None:
            raise ValueError("conta por CPA precisa de alvo_cpa")
        if self.metrica_principal == "roas" and self.alvo_roas is None:
            raise ValueError("conta por ROAS precisa de alvo_roas")
        if self.teto_orcamento_mensal < self.teto_orcamento_diario:
            raise ValueError("teto mensal não pode ser menor que o teto diário")
        if self.gasto_minimo_para_julgar is None:
            if self.alvo_cpa is None:
                raise ValueError("informe gasto_minimo_para_julgar (não há alvo_cpa para derivar)")
            object.__setattr__(
                self, "gasto_minimo_para_julgar", (self.alvo_cpa * FATOR_GASTO_MINIMO)
            )
        return self


class RegrasConta(LimitesConta):
    nivel_autonomia: Literal[1, 2, 3] = 1
