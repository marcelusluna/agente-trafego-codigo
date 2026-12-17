"""Estatística do motor (ARQUITETURA.md, seção 8.4): não confundir sorte com resultado.

1. CPA (Gamma-Poisson): conversões chegam como um processo de Poisson em função do
   gasto, com taxa λ (conversões por real). Prior Gamma(α, β) em λ; depois de gastar G
   e ver C conversões, a posterior é Gamma(α + C, β + G). "CPA abaixo de L" equivale a
   "λ acima de 1/L". Sem benchmark do nicho, prior fraco Gamma(1, alvo_cpa): uma
   conversão imaginária ao custo do alvo, que pesa pouco assim que há gasto real.

2. ROAS: ROAS = λ x ticket médio. Com o ticket observado (receita / conversões), vale a
   mesma posterior de λ. Sem conversão nenhuma, usa o ticket médio da conta.

3. A/B (Beta-Binomial): chance de B ter taxa maior que A, por 20 mil amostras com
   semente fixa, para o resultado ser sempre o mesmo com os mesmos dados.
"""

from decimal import Decimal

import numpy as np
from scipy.stats import binomtest, gamma

AMOSTRAS_AB = 20_000
SEMENTE = 20_260_101


def _posterior(gasto: Decimal, conversoes: Decimal, prior_alfa: float, prior_beta: float):
    return gamma(a=prior_alfa + float(conversoes), scale=1.0 / (prior_beta + float(gasto)))


def prob_cpa_abaixo(
    gasto: Decimal,
    conversoes: Decimal,
    limite: Decimal,
    *,
    alvo_cpa: Decimal,
    prior_alfa: float = 1.0,
    prior_beta: float | None = None,
) -> float:
    """P(CPA real < limite). Prior padrão Gamma(1, alvo_cpa)."""
    beta = float(alvo_cpa) if prior_beta is None else prior_beta
    return float(_posterior(gasto, conversoes, prior_alfa, beta).sf(1.0 / float(limite)))


def prob_roas_acima(
    gasto: Decimal,
    conversoes: Decimal,
    receita: Decimal,
    limite: Decimal,
    *,
    ticket_medio_conta: Decimal | None,
    alvo_roas: Decimal,
) -> float:
    """P(ROAS real > limite). Sem ticket (nem do anúncio nem da conta), devolve 0."""
    ticket = receita / conversoes if conversoes > 0 else ticket_medio_conta
    if not ticket or ticket <= 0:
        return 0.0
    # Prior equivalente ao do CPA: uma conversão ao custo que bate o alvo de ROAS.
    cpa_do_alvo = ticket / alvo_roas
    lam_minimo = float(limite) / float(ticket)
    return float(_posterior(gasto, conversoes, 1.0, float(cpa_do_alvo)).sf(lam_minimo))


def prob_b_melhor(sucessos_a: int, total_a: int, sucessos_b: int, total_b: int) -> float:
    """P(taxa de B > taxa de A), com prior Beta(1, 1) e semente fixa."""
    for s, n in ((sucessos_a, total_a), (sucessos_b, total_b)):
        if n < 0 or s < 0 or s > n:
            raise ValueError("sucessos devem estar entre 0 e o total")
    rng = np.random.default_rng(SEMENTE)
    a = rng.beta(1 + sucessos_a, 1 + total_a - sucessos_a, AMOSTRAS_AB)
    b = rng.beta(1 + sucessos_b, 1 + total_b - sucessos_b, AMOSTRAS_AB)
    return float(np.mean(b > a))


def teste_encerrado(prob_b: float, gasto: Decimal, gasto_maximo: Decimal) -> bool:
    """Um teste A/B termina com 95% de certeza para um dos lados ou no gasto máximo."""
    return prob_b > 0.95 or prob_b < 0.05 or gasto >= gasto_maximo


def variacao_significativa(
    gasto_antes: Decimal, conv_antes: Decimal, gasto_depois: Decimal, conv_depois: Decimal
) -> tuple[bool, float]:
    """A taxa de conversão por real mudou além do acaso? Teste exato condicional: se a
    taxa fosse a mesma, as conversões do período novo seguiriam uma binomial com a
    fração do gasto do período novo. Devolve (significativa a 5%, valor-p)."""

    total = round(float(conv_antes + conv_depois))
    gasto_total = gasto_antes + gasto_depois
    if total == 0 or gasto_total <= 0 or gasto_antes <= 0 or gasto_depois <= 0:
        return False, 1.0
    p = float(gasto_depois / gasto_total)
    p_valor = float(binomtest(round(float(conv_depois)), total, p).pvalue)
    return p_valor < 0.05, p_valor
