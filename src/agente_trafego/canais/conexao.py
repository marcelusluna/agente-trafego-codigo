"""Rotas do login do Facebook (ARQUITETURA.md, seções 4.3 e 7.13).

1. `/conexao/meta/iniciar?t=...`: o botão do WhatsApp abre aqui; o link é conferido e o
   usuário segue para o login do Facebook.
2. `/conexao/meta/retorno`: o Facebook volta com o código; o link é consumido (uso
   único), o token é trocado e guardado cifrado, as contas são gravadas e o WhatsApp
   recebe a lista. A coleta dos números roda em segundo plano.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agente_trafego.canais.whatsapp.cliente import ClienteWhatsApp, get_whatsapp
from agente_trafego.config import Settings, get_settings
from agente_trafego.db.contas import contas_visiveis
from agente_trafego.db.models import (
    Conexao,
    DirecaoMensagem,
    MensagemWhatsApp,
    MetricaDiaria,
    ObjetoAnuncio,
    Plataforma,
    StatusConexao,
    StatusConta,
    Usuario,
)
from agente_trafego.db.repositorios import registrar_mensagem
from agente_trafego.db.session import get_session, get_sessionmaker
from agente_trafego.grafos.comando.numeros import reais
from agente_trafego.integracoes.coleta import coletar_conta
from agente_trafego.integracoes.meta.cliente import ErroMeta, FabricaMeta, get_fabrica_meta
from agente_trafego.integracoes.meta.conexao import conectar_meta, token_da_conta
from agente_trafego.integracoes.meta.oauth import trocar_codigo, url_login
from agente_trafego.onboarding import consumir_link, link_valido
from agente_trafego.seguranca.cripto import Cifrador, get_cifrador

log = logging.getLogger(__name__)
router = APIRouter(prefix="/conexao/meta")

Sessao = Annotated[AsyncSession, Depends(get_session)]
Config = Annotated[Settings, Depends(get_settings)]

DIAS_PRIMEIRA_COLETA = 30
MAX_CONTAS_PRIMEIRA_COLETA = 10

PAGINA = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{titulo}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:28rem;margin:4rem auto;padding:0 1.5rem;
color:#1a1a1a;line-height:1.5}}h1{{font-size:1.4rem}}</style></head>
<body><h1>{titulo}</h1><p>{texto}</p></body></html>"""


def pagina(titulo: str, texto: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(PAGINA.format(titulo=titulo, texto=texto), status_code=status)


LINK_INVALIDO = pagina(
    "Esse link não vale mais",
    "Ele é de uso único e vence em 15 minutos. Volte ao WhatsApp e mande qualquer "
    "mensagem: eu envio um link novo.",
    status=410,
)


@router.get("/iniciar")
async def iniciar(session: Sessao, settings: Config, t: str = Query(..., max_length=128)):
    if await link_valido(session, t, datetime.now(UTC)) is None:
        return LINK_INVALIDO
    return RedirectResponse(url_login(settings, t), status_code=302)


@router.get("/retorno")
async def retorno(
    session: Sessao,
    settings: Config,
    background: BackgroundTasks,
    cifrador: Annotated[Cifrador, Depends(get_cifrador)],
    fabrica: Annotated[FabricaMeta, Depends(get_fabrica_meta)],
    whatsapp: Annotated[ClienteWhatsApp, Depends(get_whatsapp)],
    sessionmaker: Annotated[async_sessionmaker[AsyncSession], Depends(get_sessionmaker)],
    state: str = Query("", max_length=128),
    code: str | None = Query(None, max_length=2048),
    error: str | None = Query(None, max_length=200),
):
    if error or not code:
        # Cancelou no Facebook: o link continua valendo até vencer.
        return pagina("Conexão cancelada", "Nada foi conectado. Se quiser tentar de novo, "
                      "volte ao WhatsApp e toque no botão outra vez.")  # fmt: skip
    usuario = await consumir_link(session, state, datetime.now(UTC))
    if usuario is None:
        return LINK_INVALIDO
    # Quem já recebeu as boas-vindas está reconectando (trocar login, liberar contas):
    # recebe só a confirmação, nunca o resumo de novo no meio da conversa.
    ja_recebeu = await session.scalar(
        select(Conexao.boas_vindas_em).where(
            Conexao.organizacao_id == usuario.organizacao_id,
            Conexao.usuario_id == usuario.id,
            Conexao.plataforma == Plataforma.META,
        )
    )
    antes = {c.id for c in await contas_visiveis(session, usuario)}
    try:
        token = await trocar_codigo(settings, code)
        r = await conectar_meta(session, usuario=usuario, token=token, cifrador=cifrador,
                                fabrica_meta=fabrica)  # fmt: skip
    except ErroMeta as e:
        log.warning("conexão recusada pela Meta (usuario=%s): %s", usuario.id, e)
        await session.commit()  # o link fica gasto: um novo sai pelo WhatsApp
        return pagina("Não deu certo", "O Facebook não liberou o acesso. Volte ao WhatsApp e "
                      "mande uma mensagem para tentar de novo.", status=400)  # fmt: skip
    log.info("facebook conectado (usuario=%s, contas=%d)", usuario.id, len(r.contas))
    if ja_recebeu is not None:
        await session.commit()
        background.add_task(reconectado, usuario_id=usuario.id,
                            organizacao_id=usuario.organizacao_id, antes=antes,
                            whatsapp=whatsapp, sessionmaker=sessionmaker, cifrador=cifrador,
                            fabrica=fabrica)  # fmt: skip
        return pagina("Pronto, conectado!", "Pode voltar ao WhatsApp e seguir de onde parou.")
    await session.execute(
        update(Conexao)
        .where(Conexao.id == r.conexao_id)
        .values(boas_vindas_iniciada_em=datetime.now(UTC), boas_vindas_em=None)
    )
    await session.commit()
    background.add_task(boas_vindas, usuario_id=usuario.id, organizacao_id=usuario.organizacao_id,
                        whatsapp=whatsapp, sessionmaker=sessionmaker, cifrador=cifrador,
                        fabrica=fabrica)  # fmt: skip
    return pagina("Pronto, conectado!", "Pode voltar ao WhatsApp: já estou olhando as suas "
                  "contas.")  # fmt: skip


async def _avisar(session: AsyncSession, whatsapp: ClienteWhatsApp, usuario: Usuario,
                  texto: str) -> None:  # fmt: skip
    for wa_id in await whatsapp.enviar_texto(usuario.telefone_whatsapp, texto):
        await registrar_mensagem(session, organizacao_id=usuario.organizacao_id,
                                 usuario_id=usuario.id, wa_message_id=wa_id,
                                 direcao=DirecaoMensagem.SAIDA, tipo="text", conteudo=texto)  # fmt: skip
    await session.commit()


async def boas_vindas(*, usuario_id, organizacao_id, whatsapp, sessionmaker, cifrador,
                      fabrica, hoje=None, retomada=False) -> None:  # fmt: skip
    """Depois da conexão: lista as contas, coleta os números e manda o primeiro resumo.

    Só marca a conexão como atendida ao terminar: se o servidor reiniciar no meio, a
    retomada (retomar_boas_vindas) refaz a coleta, que é idempotente, e manda o resumo."""
    async with sessionmaker() as session:
        usuario = await session.scalar(
            select(Usuario).where(
                Usuario.organizacao_id == organizacao_id, Usuario.id == usuario_id
            )
        )
        if usuario is not None and usuario.telefone_whatsapp:
            await _boas_vindas(session, usuario, whatsapp=whatsapp, cifrador=cifrador,
                               fabrica=fabrica, hoje=hoje, retomada=retomada)  # fmt: skip
        await session.execute(
            update(Conexao)
            .where(
                Conexao.organizacao_id == organizacao_id,
                Conexao.usuario_id == usuario_id,
                Conexao.plataforma == Plataforma.META,
            )
            .values(boas_vindas_em=datetime.now(UTC))
        )
        await session.commit()


async def reconectado(*, usuario_id, organizacao_id, antes: set, whatsapp, sessionmaker,
                      cifrador, fabrica, hoje=None) -> None:  # fmt: skip
    """Reconexão de quem já usa: uma confirmação curta e, se apareceram contas, a coleta
    delas em silêncio. Nada de resumo nem dica: a conversa segue de onde estava."""
    async with sessionmaker() as session:
        usuario = await session.scalar(
            select(Usuario).where(
                Usuario.organizacao_id == organizacao_id, Usuario.id == usuario_id
            )
        )
        if usuario is None or not usuario.telefone_whatsapp:
            return
        contas = await contas_visiveis(session, usuario)
        novas = [c for c in contas if c.id not in antes]
        if novas:
            nomes = ", ".join(c.nome for c in novas[:5])
            texto = (f"Conectado de novo. Apareceu conta nova: {nomes}. Já estou puxando os "
                     "números dela." if len(novas) == 1 else
                     f"Conectado de novo. Apareceram {len(novas)} contas novas: {nomes}. Já "
                     "estou puxando os números delas.")  # fmt: skip
        else:
            texto = (f"Conectado de novo. Seu Facebook segue enxergando {len(contas)} "
                     "conta(s). Pode seguir de onde parou.")  # fmt: skip
        await _avisar(session, whatsapp, usuario, texto)
        hoje = hoje or datetime.now(UTC).date()
        for conta in [c for c in novas if c.status == StatusConta.ATIVA][
            :MAX_CONTAS_PRIMEIRA_COLETA
        ]:
            try:
                token = await token_da_conta(session, conta, cifrador)
                await coletar_conta(session, conta, fabrica(token), dias=DIAS_PRIMEIRA_COLETA,
                                    hoje=hoje)  # fmt: skip
                await session.commit()
            except Exception:
                await session.rollback()
                log.exception("coleta da conta nova falhou (conta=%s)", conta.id)


async def _seguiu_conversando(session: AsyncSession, usuario: Usuario) -> bool:
    """O gestor mandou mensagem depois de conectar: ele já está em outro assunto."""
    inicio = await session.scalar(
        select(Conexao.boas_vindas_iniciada_em).where(
            Conexao.organizacao_id == usuario.organizacao_id,
            Conexao.usuario_id == usuario.id,
            Conexao.plataforma == Plataforma.META,
        )
    )
    if inicio is None:
        return False
    return bool(await session.scalar(
        select(func.count()).select_from(MensagemWhatsApp).where(
            MensagemWhatsApp.organizacao_id == usuario.organizacao_id,
            MensagemWhatsApp.usuario_id == usuario.id,
            MensagemWhatsApp.direcao == DirecaoMensagem.ENTRADA,
            MensagemWhatsApp.criado_em > inicio,
        )
    ))  # fmt: skip


async def retomar_boas_vindas(*, espera: float = 150, janela=timedelta(hours=2),
                              sessionmaker=None, whatsapp=None, cifrador=None,
                              fabrica=None) -> None:  # fmt: skip
    """Ao subir o servidor: termina as boas-vindas que um reinício interrompeu.

    Espera o servidor antigo ter tido tempo de terminar (ele tem até 2 minutos para
    desligar) antes de conferir, para não mandar o resumo duas vezes."""
    await asyncio.sleep(espera)
    sessionmaker = sessionmaker or get_sessionmaker()
    try:
        async with sessionmaker() as session:
            pendentes = (
                await session.execute(
                    select(Conexao.usuario_id, Conexao.organizacao_id).where(
                        Conexao.boas_vindas_em.is_(None),
                        Conexao.status == StatusConexao.ATIVA,
                        Conexao.boas_vindas_iniciada_em > datetime.now(UTC) - janela,
                    )
                )
            ).all()
    except Exception:
        log.exception("não consegui procurar boas-vindas pendentes")
        return
    for usuario_id, organizacao_id in pendentes:
        log.info("retomando boas-vindas (usuario=%s)", usuario_id)
        try:
            await boas_vindas(usuario_id=usuario_id, organizacao_id=organizacao_id,
                              whatsapp=whatsapp or get_whatsapp(), sessionmaker=sessionmaker,
                              cifrador=cifrador or get_cifrador(),
                              fabrica=fabrica or get_fabrica_meta(), retomada=True)  # fmt: skip
        except Exception:
            log.exception("retomada das boas-vindas falhou (usuario=%s)", usuario_id)


async def _boas_vindas(session, usuario, *, whatsapp, cifrador, fabrica, hoje, retomada) -> None:
    organizacao_id = usuario.organizacao_id
    contas = await contas_visiveis(session, usuario)
    ativas = [c for c in contas if c.status == StatusConta.ATIVA]
    if not contas:
        await _avisar(session, whatsapp, usuario, "Conectado! Mas esse Facebook não "
                      "enxerga nenhuma conta de anúncio. Se as contas estão em outro "
                      "perfil, me manda uma mensagem que eu envio um link novo.")  # fmt: skip
        return
    if not retomada:  # na retomada não há aviso: o usuário só recebe o resumo que faltava
        await _avisar(session, whatsapp, usuario,
                      f"Conectado! Seu Facebook enxerga {len(contas)} conta(s) de anúncio, "
                      f"{len(ativas)} ativa(s). Estou puxando os números das últimas 4 "
                      "semanas, te aviso em instantes.")  # fmt: skip
    hoje = hoje or datetime.now(UTC).date()
    for conta in ativas[:MAX_CONTAS_PRIMEIRA_COLETA]:
        try:
            token = await token_da_conta(session, conta, cifrador)
            await coletar_conta(session, conta, fabrica(token), dias=DIAS_PRIMEIRA_COLETA,
                                hoje=hoje)  # fmt: skip
            await session.commit()
        except Exception:  # uma conta com problema não impede as outras
            await session.rollback()
            log.exception("primeira coleta falhou (conta=%s)", conta.id)
    desde = hoje - timedelta(days=DIAS_PRIMEIRA_COLETA)
    gastos = dict(
        (
            await session.execute(
                select(ObjetoAnuncio.conta_id, func.sum(MetricaDiaria.gasto))
                .join(
                    ObjetoAnuncio,
                    (ObjetoAnuncio.organizacao_id == MetricaDiaria.organizacao_id)
                    & (ObjetoAnuncio.id == MetricaDiaria.objeto_id),
                )
                .where(
                    MetricaDiaria.organizacao_id == organizacao_id,
                    ObjetoAnuncio.conta_id.in_([c.id for c in ativas]),
                    MetricaDiaria.data >= desde,
                )
                .group_by(ObjetoAnuncio.conta_id)
            )
        ).all()
    )
    com_gasto = sorted((c for c in ativas if gastos.get(c.id)), key=lambda c: -gastos[c.id])
    if await _seguiu_conversando(session, usuario):
        # O resumo nunca interrompe: se ele já está perguntando, os números estão prontos
        # para a pergunta dele e o resumo não é mandado.
        await _marcar_entregue(session, usuario)
        return
    if not com_gasto:
        await _avisar(session, whatsapp, usuario, "Nenhuma das contas ativas gastou nos "
                      "últimos 30 dias. Quando alguma voltar a rodar, me chama que eu "
                      "analiso com você.")  # fmt: skip
        return
    linhas = [f"• {c.nome}: {reais(float(gastos[c.id]))}" for c in com_gasto[:5]]
    total = sum(float(gastos[c.id]) for c in com_gasto)
    await _avisar(session, whatsapp, usuario,
                  f"Pronto. Nos últimos 30 dias, {len(com_gasto)} conta(s) gastaram "
                  f"{reais(total)} no total. As que mais gastaram:\n" + "\n".join(linhas)
                  + "\n\nPor qual quer começar? Pode perguntar do jeito que quiser.")  # fmt: skip
    await _marcar_entregue(session, usuario)  # já aqui: um reinício depois não repete o resumo
    await _avisar(session, whatsapp, usuario, "Quando chegar conta nova pra você na BM, "
                  "me chama aqui com um \"atualiza minhas contas\" que eu puxo os acessos "
                  "de novo. Se precisar trocar de login, é só pedir o botão.")  # fmt: skip


async def _marcar_entregue(session: AsyncSession, usuario: Usuario) -> None:
    await session.execute(
        update(Conexao)
        .where(
            Conexao.organizacao_id == usuario.organizacao_id,
            Conexao.usuario_id == usuario.id,
            Conexao.plataforma == Plataforma.META,
        )
        .values(boas_vindas_em=datetime.now(UTC))
    )
    await session.commit()
