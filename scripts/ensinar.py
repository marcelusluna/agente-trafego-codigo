"""O gestor ensina a IA sobre uma conta (ARQUITETURA.md, seção 10.4). Na etapa 5, o mesmo
fluxo vira conversa no WhatsApp.

Uso (sempre com --telefone <seu número> --conta act_123):
  nota            --texto "Cliente em promoção até dia 15" [--ate 15/12/2026] [--do-cliente]
  preferencia     --texto "Prefiro cortar verba só quando passar 20% do alvo" [--do-cliente]
  nao-mexer       --objeto <id do anúncio, conjunto ou campanha> --motivo "..." [--ate 20/12/2026]
  correcao        --texto "Conversa aqui não é venda" [--evento lead]
  opiniao         --sugestao pausar|aumentar_orcamento|reduzir_orcamento|pedido_criativo
                  --decisao concorda|discorda|ajusta --motivo "..." [--objeto <id>]
  venda           --quantidade 3 [--valor 4500] [--data 09/12/2026] [--campanha <id>]
  listar
  remover         --id <id do ensinamento>
  ajustes                       (o que a IA propõe mudar nas regras, pelo que você recusou)
  aceitar-ajuste  --campo <campo proposto>

Nada muda nas regras sem você confirmar: `ajustes` só mostra; `aceitar-ajuste` grava uma
versão nova das regras com o motivo. `correcao --evento` também grava versão nova, porque
foi você quem disse o que conta como resultado.
"""

import argparse
import asyncio
import sys
import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from agente_trafego.db.contas import (
    ErroCadastro,
    SemPermissao,
    contas_visiveis,
    salvar_regras,
    versao_vigente,
)
from agente_trafego.db.memoria import (
    desativar_fato,
    fatos_vigentes,
    opinioes_desde,
    registrar_fato,
    registrar_opiniao,
    registrar_venda,
)
from agente_trafego.db.models import DecisaoGestor, TipoFato
from agente_trafego.db.repositorios import usuario_por_telefone
from agente_trafego.db.session import get_sessionmaker
from agente_trafego.decisao.regras import LimitesConta
from agente_trafego.memoria.aprendizado import DIAS_PADRAO, aplicar, propor_ajustes

SUGESTOES = ["pausar", "aumentar_orcamento", "reduzir_orcamento", "pedido_criativo"]


def _data(texto: str) -> date:
    try:
        return datetime.strptime(texto, "%d/%m/%Y").date()
    except ValueError as e:
        raise ErroCadastro(f"data inválida: {texto} (use DD/MM/AAAA)") from e


def _fim_do_dia(texto: str | None, fuso: str) -> datetime | None:
    if not texto:
        return None
    return datetime.combine(_data(texto), time(23, 59, 59), ZoneInfo(fuso)).astimezone(UTC)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = p.add_subparsers(dest="comando", required=True)

    def novo(nome: str) -> argparse.ArgumentParser:
        s = sub.add_parser(nome)
        s.add_argument("--telefone", required=True)
        s.add_argument("--conta", required=True)
        return s

    s = novo("nota")
    s.add_argument("--texto", required=True)
    s.add_argument("--ate")
    s.add_argument("--do-cliente", action="store_true")
    s.add_argument("--objeto")
    s = novo("preferencia")
    s.add_argument("--texto", required=True)
    s.add_argument("--do-cliente", action="store_true")
    s = novo("nao-mexer")
    s.add_argument("--objeto", required=True)
    s.add_argument("--motivo", required=True)
    s.add_argument("--ate")
    s = novo("correcao")
    s.add_argument("--texto", required=True)
    s.add_argument("--evento")
    s = novo("opiniao")
    s.add_argument("--sugestao", required=True, choices=SUGESTOES)
    s.add_argument("--decisao", required=True, choices=[d.value for d in DecisaoGestor])
    s.add_argument("--motivo", required=True)
    s.add_argument("--objeto")
    s = novo("venda")
    s.add_argument("--quantidade", required=True, type=int)
    s.add_argument("--valor")
    s.add_argument("--data")
    s.add_argument("--campanha")
    novo("listar")
    s = novo("remover")
    s.add_argument("--id", required=True)
    novo("ajustes")
    s = novo("aceitar-ajuste")
    s.add_argument("--campo", required=True)
    return p


async def _executar(a: argparse.Namespace) -> int:
    ref = a.conta.removeprefix("act_")
    async with get_sessionmaker()() as s:
        encontrado = await usuario_por_telefone(s, a.telefone)
        if encontrado is None:
            print("Usuário não encontrado.")
            return 1
        usuario, _org = encontrado
        contas = [c for c in await contas_visiveis(s, usuario) if c.conta_externa_id == ref]
        if not contas:
            print("Conta não encontrada entre as que você enxerga.")
            return 1
        conta = contas[0]
        agora = datetime.now(UTC)

        if a.comando in ("nota", "preferencia", "nao-mexer", "correcao"):
            tipo = {"nota": TipoFato.CONTEXTO, "preferencia": TipoFato.PREFERENCIA,
                    "nao-mexer": TipoFato.PROTECAO, "correcao": TipoFato.CORRECAO}[a.comando]  # fmt: skip
            fato = await registrar_fato(
                s, usuario=usuario, conta=conta, tipo=tipo,
                texto=getattr(a, "texto", None) or a.motivo,
                objeto_externo_id=getattr(a, "objeto", None),
                valido_ate=_fim_do_dia(getattr(a, "ate", None), conta.fuso),
                do_cliente=getattr(a, "do_cliente", False),
            )  # fmt: skip
            print(f"Anotado ({tipo.value}). id {fato.id}")
            if tipo == TipoFato.PROTECAO:
                print("O motor não sugere nada nesse objeto (nem pausa no conjunto ou campanha "
                      "dele)" + (f" até {a.ate}." if a.ate else " até você remover."))  # fmt: skip
            if a.comando == "correcao" and a.evento:
                regra = await versao_vigente(s, organizacao_id=conta.organizacao_id,
                                             conta_id=conta.id)  # fmt: skip
                if regra is None:
                    print("A conta ainda não tem metas; o evento entra quando você definir "
                          "(definir_regras.py --evento-conversao).")  # fmt: skip
                else:
                    campos = {k: getattr(regra, k) for k in LimitesConta.model_fields}
                    campos["metrica_principal"] = getattr(campos["metrica_principal"], "value",
                                                          campos["metrica_principal"])  # fmt: skip
                    campos["evento_conversao"] = a.evento
                    nova = await salvar_regras(s, usuario=usuario, conta=conta,
                                               limites=LimitesConta(**campos), motivo=a.texto)  # fmt: skip
                    print(f"Regras v{nova.versao}: agora conta como resultado '{a.evento}'.")
        elif a.comando == "opiniao":
            await registrar_opiniao(
                s, usuario=usuario, conta=conta, tipo_sugestao=a.sugestao,
                decisao=DecisaoGestor(a.decisao), motivo=a.motivo, objeto_externo_id=a.objeto,
            )  # fmt: skip
            print("Opinião registrada.")
            if a.decisao == "discorda" and a.objeto:
                print(f"Não sugiro '{a.sugestao}' nesse objeto pelos próximos 7 dias.")
        elif a.comando == "venda":
            try:
                valor = Decimal(a.valor.replace(".", "").replace(",", ".")) if a.valor else None
            except InvalidOperation as e:
                raise ErroCadastro(f"valor inválido: {a.valor}") from e
            await registrar_venda(
                s, usuario=usuario, conta=conta, quantidade=a.quantidade, valor=valor,
                data=_data(a.data) if a.data else agora.astimezone(ZoneInfo(conta.fuso)).date(),
                campanha_externo_id=a.campanha,
            )  # fmt: skip
            print("Venda registrada.")
        elif a.comando == "listar":
            fatos = await fatos_vigentes(s, conta, agora)
            print(
                f"Ensinamentos válidos de {conta.nome}:" if fatos else "Nenhum ensinamento ainda."
            )
            for f in fatos:
                alvo = f" [objeto {f.objeto_externo_id}]" if f.objeto_externo_id else ""
                escopo = " (cliente)" if f.cliente_id else ""
                ate = (
                    f" até {f.valido_ate.astimezone(ZoneInfo(conta.fuso)):%d/%m/%Y}"
                    if f.valido_ate
                    else ""
                )
                print(f"- {f.tipo.value}{escopo}{alvo}: {f.texto}{ate}  id {f.id}")
            opinioes = await opinioes_desde(s, conta, agora - timedelta(days=DIAS_PADRAO))
            if opinioes:
                print(f"\nOpiniões nos últimos {DIAS_PADRAO} dias:")
                for o in opinioes:
                    print(f"- {o.criado_em:%d/%m} {o.decisao.value} de {o.tipo_sugestao}"
                          + (f" em {o.objeto_externo_id}" if o.objeto_externo_id else "")
                          + f": {o.motivo}")  # fmt: skip
        elif a.comando == "remover":
            try:
                fato_id = uuid.UUID(a.id)
            except ValueError as e:
                raise ErroCadastro("id inválido") from e
            await desativar_fato(s, usuario=usuario, conta=conta, fato_id=fato_id)
            print("Ensinamento removido (fica no histórico).")
        else:  # ajustes / aceitar-ajuste
            regra = await versao_vigente(s, organizacao_id=conta.organizacao_id, conta_id=conta.id)
            if regra is None:
                print("A conta ainda não tem metas definidas; não há regra para ajustar.")
                return 1
            campos = {k: getattr(regra, k) for k in LimitesConta.model_fields}
            campos["metrica_principal"] = getattr(campos["metrica_principal"], "value",
                                                  campos["metrica_principal"])  # fmt: skip
            limites = LimitesConta(**campos)
            opinioes = await opinioes_desde(s, conta, agora - timedelta(days=DIAS_PADRAO))
            ajustes = propor_ajustes(opinioes, limites, agora, desde=regra.criado_em)
            if a.comando == "ajustes":
                if not ajustes:
                    print("Nenhum ajuste proposto: suas discordâncias ainda não formam padrão.")
                for aj in ajustes:
                    print(f"- {aj.campo}: {aj.valor_atual} -> {aj.valor_novo}\n  {aj.explicacao}")
                    for m in aj.motivos_do_gestor:
                        print(f"    você disse: {m}")
                    print(f"  Para aceitar: ensinar.py aceitar-ajuste ... --campo {aj.campo}")
            else:
                aj = next((x for x in ajustes if x.campo == a.campo), None)
                if aj is None:
                    print("Esse ajuste não está proposto agora. Rode `ajustes` para ver.")
                    return 1
                nova = await salvar_regras(s, usuario=usuario, conta=conta,
                                           limites=aplicar(limites, aj), motivo=aj.explicacao)  # fmt: skip
                print(f"Regras v{nova.versao}: {aj.campo} {aj.valor_atual} -> {aj.valor_novo}.")
        await s.commit()
    return 0


def main() -> int:
    a = _parser().parse_args()
    try:
        return asyncio.run(_executar(a))
    except (ErroCadastro, SemPermissao) as e:
        print(f"Não deu: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
