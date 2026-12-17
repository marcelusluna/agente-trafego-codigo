"""Montadores de dados para os testes do motor de decisão."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from agente_trafego.decisao.regras import RegrasConta
from agente_trafego.decisao.tipos import DadosConta, EstadoConta, LinhaDia, Objeto, Tipo

HOJE = date(2026, 12, 10)
AGORA = datetime(2026, 12, 10, 12, tzinfo=UTC)
ONTEM = HOJE - timedelta(days=1)
D = Decimal


def regras(**kw) -> RegrasConta:
    base = {
        "metrica_principal": "cpa",
        "alvo_cpa": D(10),
        "teto_orcamento_diario": D(500),
        "teto_orcamento_mensal": D(100000),
    }
    return RegrasConta(**(base | kw))


def campanha(id_="c1", **kw) -> Objeto:
    kw.setdefault("ativo", True)
    return Objeto(id=id_, tipo=Tipo.CAMPANHA, nome=f"Campanha {id_}", **kw)


def conjunto(id_="s1", pai="c1", **kw) -> Objeto:
    kw.setdefault("ativo", True)
    return Objeto(id=id_, tipo=Tipo.CONJUNTO, nome=f"Conjunto {id_}", pai_id=pai, **kw)


def anuncio(id_="a1", pai="s1", **kw) -> Objeto:
    kw.setdefault("ativo", True)
    return Objeto(id=id_, tipo=Tipo.ANUNCIO, nome=f"Anúncio {id_}", pai_id=pai, **kw)


def dias(
    anuncio_id="a1",
    conjunto_id="s1",
    campanha_id="c1",
    n=21,
    fim=ONTEM,
    gasto=10,
    conversoes=1,
    impressoes=1000,
    cliques=20,
    alcance=None,
    cliques_link=None,
    receita=0,
    acoes=None,
) -> list[LinhaDia]:
    """`n` dias iguais terminando em `fim`. Valores podem ser funções do índice do dia
    (0 = mais antigo)."""

    def v(x, i):
        return x(i) if callable(x) else x

    out = []
    for i in range(n):
        imp = v(impressoes, i)
        clq = v(cliques, i)
        out.append(
            LinhaDia(
                anuncio_id=anuncio_id,
                conjunto_id=conjunto_id,
                campanha_id=campanha_id,
                data=fim - timedelta(days=n - 1 - i),
                gasto=D(str(v(gasto, i))),
                impressoes=imp,
                alcance=v(alcance, i) if alcance is not None else imp,
                cliques=clq,
                cliques_link=v(cliques_link, i) if cliques_link is not None else clq,
                conversoes=D(str(v(conversoes, i))),
                receita=D(str(v(receita, i))),
                acoes={k: D(str(v(x, i))) for k, x in (acoes or {}).items()},
            )
        )
    return out


def dados(objetos, linhas, **kw) -> DadosConta:
    estado = kw.pop("estado", EstadoConta(ativa=True, gasto_mes=D(0), dias_restantes_mes=21))
    return DadosConta(
        hoje=HOJE,
        agora=AGORA,
        estado=estado,
        objetos=tuple(objetos),
        dias=tuple(linhas),
        **kw,
    )
