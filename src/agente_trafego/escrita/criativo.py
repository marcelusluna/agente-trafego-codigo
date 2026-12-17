"""Subir uma foto ou um vídeo do WhatsApp como anúncio novo, pausado, num conjunto que
já existe (fases A e B do plano de escrita).

Conversa:
1. O gestor manda a mídia. Se houver mais de uma conta possível, a IA pergunta qual.
2. A IA propõe: conjunto com o melhor custo por resultado (ou o que o gestor citou),
   anúncio de referência (destino, botão e texto são copiados dele), nome no padrão da
   conta e o que ele precisa saber antes. Botões: Confirmar, Ajustar e Cancelar.
3. Confirmado, cria imagem ou vídeo, criativo e anúncio PAUSADO, confere na Meta e
   registra tudo em `acoes_executadas`.

Travas: escrita desligável pela configuração, assistente não cria, só contas que o
Facebook do próprio gestor enxerga e que estão ativas, confirmação vale 15 minutos,
toque duplo não cria duas vezes (trava por conta + chave de idempotência).
"""

import logging
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.conversa import obter_conversa, pendente_valido
from agente_trafego.db.leitura_decisao import montar_dados
from agente_trafego.db.models import (
    AcaoExecutada,
    ContaAnuncio,
    Conversa,
    MetricaDiaria,
    ObjetoAnuncio,
    Papel,
    StatusAcao,
    TipoObjetoAnuncio,
    Usuario,
)
from agente_trafego.decisao.tipos import Tipo
from agente_trafego.escrita import publicacao
from agente_trafego.escrita.analise import (
    DIAS_ANALISE,
    Candidato,
    HistoricoCriativo,
    SpecInvalida,
    alerta_historico,
    analisar_conjuntos,
    anuncio_citado,
    citados,
    cpa_da_conta,
    destino_legivel,
    insights,
    montar_spec,
    proximo_nome,
    rotulo,
    rotulo_do_nome,
)
from agente_trafego.escrita.comum import (
    contas_ativas as _contas_ativas,
)
from agente_trafego.escrita.comum import (
    deps as _deps,
)
from agente_trafego.escrita.comum import (
    escrita_ativa as _escrita_ativa,
)
from agente_trafego.escrita.comum import (
    marcar as _marcar,
)
from agente_trafego.escrita.comum import travar_conta
from agente_trafego.grafos.comando.estado import Botao, Saida
from agente_trafego.grafos.comando.numeros import reais
from agente_trafego.integracoes.meta.cliente import ErroMeta
from agente_trafego.integracoes.meta.conexao import SemConexaoMeta, token_do_usuario

log = logging.getLogger(__name__)

LIMITE_BYTES = {"image": 5 * 1024 * 1024, "video": 16 * 1024 * 1024}
MIMES = {"image": {"image/jpeg", "image/png"}, "video": {"video/mp4", "video/3gpp"}}
REFERENCIAS_TENTADAS = 3

CONFIRMAR, AJUSTAR, CANCELAR = "criativo:confirmar", "criativo:ajustar", "criativo:cancelar"
BOTOES = [Botao(CONFIRMAR, "Confirmar"), Botao(AJUSTAR, "Ajustar"), Botao(CANCELAR, "Cancelar")]

DESLIGADA = ("Por enquanto não estou subindo anúncios por aqui, só analisando. "
             "Não criei nada na sua conta.")  # fmt: skip
SO_CONSULTA = ("Seu acesso aqui é de consulta, então não subo anúncio pelo seu pedido. "
               "Quem cuida da conta pode subir.")  # fmt: skip
VENCEU = ("Essa confirmação venceu (vale 15 minutos) e não criei nada. Me manda a mídia de "
          "novo que eu refaço a proposta.")  # fmt: skip
CANCELADO = "Cancelado, não subi nada."


def _midia(tipo: str) -> str:
    return {"video": "o vídeo", "post": "o post do Instagram"}.get(tipo, "a imagem")


def em_andamento(conversa: Conversa, texto: str, agora: datetime) -> bool:
    pend = pendente_valido(conversa, agora)
    return texto.startswith("criativo:") or bool(pend and pend.get("tipo") == "criativo")


# --- 1. a mídia chega ---


async def receber_midia(
    session: AsyncSession,
    usuario: Usuario,
    *,
    tipo: str,
    midia_id: str | None,
    mime: str | None,
    legenda: str | None,
    agora: datetime,
    ctx,
) -> Saida:
    if tipo not in MIMES or not midia_id:
        return Saida(["Por aqui eu recebo foto ou vídeo para subir como anúncio."])
    if not _escrita_ativa(ctx):
        return Saida([DESLIGADA])
    if usuario.papel == Papel.ASSISTENTE:
        return Saida([SO_CONSULTA])
    contas = await _contas_ativas(session, usuario)
    if not contas:
        return Saida([(f"Recebi {_midia(tipo)}, mas não achei nenhuma conta ativa no seu "
                      "Facebook para subir.")])  # fmt: skip
    conversa = await obter_conversa(session, usuario)
    pend = {"tipo": "criativo", "chave": uuid.uuid4().hex,
            "midia": {"id": midia_id, "tipo": tipo, "mime": mime}, "legenda": legenda or ""}  # fmt: skip
    citadas = citados([(str(c.id), c.nome) for c in contas], legenda)
    conta = None
    if len(citadas) == 1:
        conta = next(c for c in contas if str(c.id) == citadas[0])
    elif len(contas) == 1:
        conta = contas[0]
    elif conversa.ultima_conta_id and any(c.id == conversa.ultima_conta_id for c in contas):
        conta = next(c for c in contas if c.id == conversa.ultima_conta_id)
        pend["conta_pela_conversa"] = True
    if conta is None:
        opcoes = [c for c in contas if not citadas or str(c.id) in citadas][:10]
        pend.update(etapa="conta", opcoes=[{"id": str(c.id), "nome": c.nome} for c in opcoes])
        _marcar(conversa, pend, agora)
        lista = "\n".join(f"{i}. {c.nome}" for i, c in enumerate(opcoes, 1))
        return Saida([f"Recebi {_midia(tipo)}. Em qual conta eu subo?\n{lista}"])
    return await _propor(session, usuario, conversa, pend, conta, agora, ctx)


async def receber_post(
    session: AsyncSession, usuario: Usuario, *, post: dict[str, str], legenda: str | None,
    agora: datetime, ctx,
) -> Saida:  # fmt: skip
    """Link de um post do Instagram: mesma conversa da mídia, com o próprio post."""
    if not _escrita_ativa(ctx):
        return Saida([DESLIGADA])
    if usuario.papel == Papel.ASSISTENTE:
        return Saida([SO_CONSULTA])
    contas = await _contas_ativas(session, usuario)
    if not contas:
        return Saida([("Recebi o link, mas não achei nenhuma conta ativa no seu Facebook para "
                      "subir.")])  # fmt: skip
    conversa = await obter_conversa(session, usuario)
    pend = {"tipo": "criativo", "chave": uuid.uuid4().hex, "midia": post,
            "legenda": legenda or ""}  # fmt: skip
    citadas = citados([(str(c.id), c.nome) for c in contas], legenda)
    conta = None
    if len(citadas) == 1:
        conta = next(c for c in contas if str(c.id) == citadas[0])
    elif len(contas) == 1:
        conta = contas[0]
    elif conversa.ultima_conta_id and any(c.id == conversa.ultima_conta_id for c in contas):
        conta = next(c for c in contas if c.id == conversa.ultima_conta_id)
        pend["conta_pela_conversa"] = True
    if conta is None:
        opcoes = [c for c in contas if not citadas or str(c.id) in citadas][:10]
        pend.update(etapa="conta", opcoes=[{"id": str(c.id), "nome": c.nome} for c in opcoes])
        _marcar(conversa, pend, agora)
        lista = "\n".join(f"{i}. {c.nome}" for i, c in enumerate(opcoes, 1))
        return Saida([f"Recebi o post do Instagram. Em qual conta eu subo?\n{lista}"])
    return await _propor(session, usuario, conversa, pend, conta, agora, ctx)


# --- 2. a proposta ---


def _botao(spec: dict[str, Any]) -> str:
    return "" if spec.get("publicacao") else ", com o mesmo botão do anúncio de referência"


async def _referencia(meta, candidato: Candidato, post: bool = False) -> tuple[dict, dict] | None:
    """O melhor anúncio do conjunto cujo formato dá para copiar: (anúncio, spec). Para subir
    um post, serve também referência que já é post do Instagram."""
    for anuncio in candidato.anuncios_por_desempenho()[:REFERENCIAS_TENTADAS]:
        try:
            dados = await meta.criativo_do_anuncio(anuncio.id)
        except ErroMeta:
            continue
        criativo_ref = dados.get("creative") or {}
        spec = criativo_ref.get("object_story_spec")
        try:
            montar_spec(spec)
        except SpecInvalida:
            spec = publicacao.spec_de_post(criativo_ref) if post else None
            if spec is None:
                continue
        return {"id": anuncio.id, "nome": anuncio.nome}, spec
    return None


async def _propor(
    session: AsyncSession,
    usuario: Usuario,
    conversa: Conversa,
    pend: dict[str, Any],
    conta: ContaAnuncio,
    agora: datetime,
    ctx,
    termos: str | None = None,
) -> Saida:
    tipo = pend["midia"]["tipo"]
    dados, _ = await montar_dados(session, conta, agora=agora)
    candidatos = analisar_conjuntos(dados, termos if termos is not None else pend["legenda"])
    if not candidatos:
        _marcar(conversa, None, agora)
        return Saida([(f"Não achei conjunto ativo na {conta.nome} para receber {_midia(tipo)}. "
                      "Por enquanto eu subo anúncio só em conjunto que já está rodando.")])  # fmt: skip
    cifrador, fabrica = _deps(ctx)
    try:
        meta = fabrica(await token_do_usuario(session, usuario, cifrador))
    except SemConexaoMeta:
        return Saida(["Seu acesso ao Facebook venceu. Me pede o botão para conectar de novo."])
    escolhido, ref = None, None
    for c in candidatos[:3]:  # o melhor conjunto pode ter só formatos que não dá para copiar
        ref = await _referencia(meta, c, post=tipo == "post")
        if ref:
            escolhido = c
            break
    if escolhido is None or ref is None:
        _marcar(conversa, None, agora)
        return Saida([("Os anúncios dos melhores conjuntos dessa conta são carrossel, catálogo "
                      "ou publicação impulsionada, e esses eu ainda não sei copiar. Não "
                      "criei nada.")])  # fmt: skip
    anuncio_ref, spec = ref
    if tipo == "post":
        try:
            pend["post"] = await publicacao.localizar(meta, spec, pend["midia"]["shortcode"])
            await publicacao.conferir(meta, conta.conta_externa_id, conta.nome, spec,
                                      pend["post"])  # fmt: skip
        except publicacao.PostIndisponivel as e:
            _marcar(conversa, None, agora)
            return Saida(e.textos)
    nomes_conta = [o.nome for o in dados.objetos if o.tipo == Tipo.ANUNCIO]
    nomes_conj = [o.nome for o in dados.filhos(escolhido.conjunto.id)]
    historico = await _historico_citado(session, conta, dados, pend["legenda"])
    pend["historico"] = None
    if historico is not None:
        h, conjunto_antigo = historico
        pend["historico"] = alerta_historico(
            h, dados.evento_conversao, conjunto_antigo == escolhido.conjunto.id
        )
    pend.update(
        etapa="confirmar", conta_id=str(conta.id), conta_externa=conta.conta_externa_id,
        conjunto={"id": escolhido.conjunto.id, "nome": escolhido.conjunto.nome},
        referencia={**anuncio_ref, "spec": spec},
        nome=proximo_nome(nomes_conta, nomes_conj, tipo, dados.hoje,
                          rotulo_do_nome(historico[0].nome) if historico else None),
    )  # fmt: skip
    conversa.ultima_conta_id = conta.id
    textos = _textos_proposta(pend, escolhido, dados.evento_conversao, cpa_da_conta(dados), conta)
    _marcar(conversa, pend, agora)
    return Saida(textos, botoes=BOTOES)


def _textos_proposta(pend, c: Candidato, evento, cpa_conta, conta: ContaAnuncio) -> list[str]:
    tipo = pend["midia"]["tipo"]
    campanha = f', da campanha "{c.campanha.nome}"' if c.campanha else ""
    onde = f" na {conta.nome}" if pend.pop("conta_pela_conversa", False) else ""
    abre = f'Recebi {_midia(tipo)}. Sugiro subir{onde} no conjunto "{c.conjunto.nome}"{campanha}.'
    if c.cpa is not None:
        media = f", contra {reais(cpa_conta)} na média da conta" if cpa_conta else ""
        abre += (f" É o de menor custo por {rotulo(evento)} nos últimos {DIAS_ANALISE} dias: "
                 f"{reais(c.cpa)} (custo por resultado){media}.")  # fmt: skip
    elif c.totais.gasto:
        abre += f" É o conjunto ativo que mais entregou nos últimos {DIAS_ANALISE} dias."
    ref = pend["referencia"]
    if tipo == "post":
        texto = "a legenda do próprio post (curtidas e comentários continuam somando nele)"
    elif pend.get("texto"):
        texto = f'"{pend["texto"][:200]}"'
    else:
        texto = f'o mesmo do "{ref["nome"]}", o anúncio que mais traz resultado nesse conjunto'
    destino = destino_legivel(ref["spec"])
    fecha = (f"Vou criar assim, pausado:\nNome: {pend['nome']}\nTexto: {texto}\n"
             f"Destino: {destino}{_botao(ref['spec'])}\nConfirma?")  # fmt: skip
    meio = insights(c, evento)
    if pend.get("historico"):  # o histórico do criativo vem antes do resto
        meio = f"{pend['historico']}\n\n{meio}"
    return [abre, meio, fecha]


async def _historico_citado(
    session: AsyncSession, conta: ContaAnuncio, dados, legenda: str | None
) -> tuple[HistoricoCriativo, str | None] | None:
    """Histórico completo (tudo o que foi coletado) do anúncio que o gestor citou."""
    anuncios = list(await session.scalars(
        select(ObjetoAnuncio).where(
            ObjetoAnuncio.organizacao_id == conta.organizacao_id,
            ObjetoAnuncio.conta_id == conta.id,
            ObjetoAnuncio.tipo == TipoObjetoAnuncio.ANUNCIO,
        )
    ))  # fmt: skip
    alvo_id = anuncio_citado([(str(o.id), o.nome) for o in anuncios], legenda)
    if alvo_id is None:
        return None
    alvo = next(o for o in anuncios if str(o.id) == alvo_id)
    evento = dados.evento_conversao
    linhas = list(await session.scalars(
        select(MetricaDiaria).where(MetricaDiaria.organizacao_id == conta.organizacao_id,
                                    MetricaDiaria.objeto_id == alvo.id)
    ))  # fmt: skip
    com_gasto = [m for m in linhas if m.gasto > 0]

    def resultados(m: MetricaDiaria) -> Decimal:
        return (
            Decimal(str(((m.acoes or {}).get("acoes") or {}).get(evento, 0)))
            if evento
            else Decimal(0)
        )

    inicio = min((m.data for m in com_gasto), default=None)
    fim = max((m.data for m in com_gasto), default=None)
    cpa_conta = None
    if inicio and fim:
        da_conta = list(await session.scalars(
            select(MetricaDiaria).join(ObjetoAnuncio, ObjetoAnuncio.id == MetricaDiaria.objeto_id)
            .where(ObjetoAnuncio.organizacao_id == conta.organizacao_id,
                   ObjetoAnuncio.conta_id == conta.id,
                   MetricaDiaria.data >= inicio, MetricaDiaria.data <= fim)
        ))  # fmt: skip
        r = sum((resultados(m) for m in da_conta), Decimal(0))
        cpa_conta = sum((m.gasto for m in da_conta), Decimal(0)) / r if r else None
    conjunto = await session.get(ObjetoAnuncio, alvo.pai_id) if alvo.pai_id else None
    h = HistoricoCriativo(
        nome=alvo.nome, conjunto=conjunto.nome if conjunto else None,
        gasto=sum((m.gasto for m in linhas), Decimal(0)),
        resultados=sum((resultados(m) for m in linhas), Decimal(0)),
        inicio=inicio, fim=fim, cpa_conta=cpa_conta,
    )  # fmt: skip
    return h, (conjunto.externo_id if conjunto else None)


# --- 3. as respostas do gestor ---


async def responder(
    session: AsyncSession, usuario: Usuario, texto: str, *, agora: datetime, ctx
) -> Saida | None:
    """Resposta a uma conversa de criativo em andamento. None: não era sobre isso."""
    conversa = await obter_conversa(session, usuario)
    pend = pendente_valido(conversa, agora)
    if not pend or pend.get("tipo") != "criativo":
        return Saida([VENCEU]) if texto.startswith("criativo:") else None
    etapa = pend.get("etapa")
    if etapa == "feito":
        if texto == CONFIRMAR:
            r = pend.get("resultado") or {}
            return Saida([(f'Esse anúncio já foi criado: "{r.get("nome")}", pausado no conjunto '
                          f'"{pend["conjunto"]["nome"]}". Não criei outro.')])  # fmt: skip
        return None if not texto.startswith("criativo:") else Saida([VENCEU])
    if texto == CANCELAR:
        _marcar(conversa, None, agora)
        return Saida([CANCELADO])
    if etapa == "conta":
        return await _escolher_conta(session, usuario, conversa, pend, texto, agora, ctx)
    if texto == CONFIRMAR and etapa in ("confirmar", "ajustar"):
        return await executar(session, usuario, conversa, pend, agora=agora, ctx=ctx)
    if texto == AJUSTAR:
        pend["etapa"] = "ajustar"
        _marcar(conversa, pend, agora)
        return Saida([("O que muda? Me manda o texto novo do anúncio, ou o nome do conjunto "
                      "onde prefere subir.")])  # fmt: skip
    if etapa == "ajustar" and not texto.rstrip().endswith("?"):
        return await _ajustar(session, usuario, conversa, pend, texto, agora, ctx)
    _marcar(conversa, None, agora)  # mudou de assunto: a proposta fica para trás
    return None


async def _escolher_conta(session, usuario, conversa, pend, texto, agora, ctx) -> Saida | None:
    opcoes = pend.get("opcoes") or []
    t = texto.strip().rstrip(".")
    escolha = None
    if t.isdigit() and 1 <= int(t) <= len(opcoes):
        escolha = opcoes[int(t) - 1]["id"]
    else:
        achadas = citados([(o["id"], o["nome"]) for o in opcoes], texto)
        escolha = achadas[0] if len(achadas) == 1 else None
    conta = next((c for c in await _contas_ativas(session, usuario) if str(c.id) == escolha),
                 None)  # fmt: skip
    if conta is None:
        _marcar(conversa, None, agora)
        return None
    return await _propor(session, usuario, conversa, pend, conta, agora, ctx)


async def _ajustar(session, usuario, conversa, pend, texto, agora, ctx) -> Saida:
    conta = next((c for c in await _contas_ativas(session, usuario)
                  if str(c.id) == pend["conta_id"]), None)  # fmt: skip
    if conta is None:
        _marcar(conversa, None, agora)
        return Saida(["Você não tem mais acesso a essa conta, então não subi nada."])
    dados, _ = await montar_dados(session, conta, agora=agora)
    conjuntos = [(o.id, o.nome) for o in dados.objetos if o.tipo == Tipo.CONJUNTO and o.ativo]
    if len(citados(conjuntos, texto)) == 1:
        return await _propor(session, usuario, conversa, pend, conta, agora, ctx, termos=texto)
    if pend["midia"]["tipo"] == "post":
        return Saida([("No post do Instagram o texto é a legenda do próprio post, então não "
                       "dá para trocar por aqui. Me manda o nome do conjunto onde prefere "
                       "subir, ou o vídeo como arquivo se quiser outro texto.")],
                     botoes=BOTOES)  # fmt: skip
    if len(texto.strip()) < 10:
        return Saida([("Não achei esse conjunto entre os ativos. Me manda o nome como aparece "
                      "no Gerenciador, ou o texto novo do anúncio.")])  # fmt: skip
    pend["texto"] = texto.strip()
    pend["etapa"] = "confirmar"
    _marcar(conversa, pend, agora)
    return Saida([(f'Troquei o texto. Fica assim, pausado:\nNome: {pend["nome"]}\n'
                  f'Conjunto: {pend["conjunto"]["nome"]}\nTexto: "{pend["texto"][:200]}"\n'
                  "Confirma?")], botoes=BOTOES)  # fmt: skip


# --- 4. a execução ---


def _link(conta_externa: str, anuncio_id: str) -> str:
    return (f"https://adsmanager.facebook.com/adsmanager/manage/ads?act={conta_externa}"
            f"&selected_ad_ids={anuncio_id}")  # fmt: skip


def _feito(pend, conjunto_nome, nome, anuncio_id) -> Saida:
    texto = (f'Subi no seu gerenciador e deixei pausado para você ativar: "{nome}", no '
             f'conjunto "{conjunto_nome}". Quando ativar, me pergunta em 2 ou 3 dias como ele '
             "está indo contra os outros do conjunto.")  # fmt: skip
    return Saida([texto], link=("Ver no Gerenciador", _link(pend["conta_externa"], anuncio_id)))


async def executar(
    session: AsyncSession, usuario: Usuario, conversa: Conversa, pend: dict, *, agora, ctx
) -> Saida:
    if not _escrita_ativa(ctx):
        _marcar(conversa, None, agora)
        return Saida([DESLIGADA])
    if usuario.papel == Papel.ASSISTENTE:
        _marcar(conversa, None, agora)
        return Saida([SO_CONSULTA])
    conta = next((c for c in await _contas_ativas(session, usuario)
                  if str(c.id) == pend["conta_id"]), None)  # fmt: skip
    if conta is None:
        _marcar(conversa, None, agora)
        return Saida([("Você não tem mais acesso a essa conta, ou ela não está ativa. Não "
                      "criei nada.")])  # fmt: skip
    # Uma ação por vez na conta, mesmo vinda de outro gestor que a enxerga.
    await travar_conta(session, conta)
    anterior = await session.scalar(
        select(AcaoExecutada).where(AcaoExecutada.chave_idempotencia == pend["chave"])
    )
    if anterior is not None and anterior.status in (StatusAcao.OK, StatusAcao.DIVERGENTE):
        return Saida([f'Esse anúncio já foi criado: "{pend["nome"]}". Não criei outro.'])
    if anterior is not None:
        return Saida([("Essa criação já foi tentada e não deu certo. Me manda a mídia de novo "
                      "que eu refaço a proposta.")])  # fmt: skip
    acao = AcaoExecutada(
        organizacao_id=usuario.organizacao_id,
        chave_idempotencia=pend["chave"],
        conta_id=conta.id,
        tipo="criar_anuncio",
        origem="comando",
        pedido_por=usuario.id,
        pedido={
            k: pend.get(k) for k in ("midia", "post", "conjunto", "referencia", "nome", "texto")
        },
        estado_antes={"conjunto_id": pend["conjunto"]["id"]},
        estado_depois={},
        status=StatusAcao.EM_ANDAMENTO,
    )
    session.add(acao)
    await session.flush()
    feito: dict[str, Any] = {}
    try:
        saida = await _criar(session, usuario, conta, pend, feito, ctx)
        acao.status = StatusAcao.OK if feito.get("conferido") else StatusAcao.DIVERGENTE
        acao.objeto_externo_id = feito.get("anuncio_id")
    except _Recusa as e:
        acao.status, acao.erro = StatusAcao.BLOQUEADA, str(e)
        saida = Saida([str(e)])
    except Exception as e:
        log.exception("falha ao criar anúncio (acao=%s)", acao.id)
        acao.status = StatusAcao.PARCIAL if feito.get("criativo_id") else StatusAcao.FALHOU
        acao.erro = str(e)[:2000]
        saida = Saida([_mensagem_falha(e, feito)])
    acao.estado_depois = feito
    await session.flush()
    if acao.status in (StatusAcao.OK, StatusAcao.DIVERGENTE):
        pend.update(etapa="feito", resultado={"nome": pend["nome"], **feito})
        _marcar(conversa, pend, agora)
    else:
        _marcar(conversa, None, agora)
    return saida


class _Recusa(Exception):
    """Motivo conhecido para não criar, já escrito para o gestor."""


async def _criar(session, usuario, conta, pend, feito: dict, ctx) -> Saida:
    midia = pend["midia"]
    cifrador, fabrica = _deps(ctx)
    if midia["tipo"] == "post":
        meta = fabrica(await token_do_usuario(session, usuario, cifrador))
        campos = publicacao.campos_do_criativo(pend["referencia"]["spec"], pend["post"])
        feito["post_id"] = pend["post"]["id"]
        feito["criativo_id"] = await meta.criar_criativo(conta.conta_externa_id, pend["nome"],
                                                         None, campos=campos)  # fmt: skip
        return await _anuncio(meta, conta, pend, feito)
    if ctx.whatsapp is None:
        raise RuntimeError("sem cliente do WhatsApp para baixar a mídia")
    dados, mime = await ctx.whatsapp.baixar_midia(midia["id"])
    mime = (mime or midia.get("mime") or "").split(";")[0].strip()
    if len(dados) > LIMITE_BYTES[midia["tipo"]]:
        raise _Recusa(f"{_midia(midia['tipo']).capitalize()} passou do limite "
                      f"({len(dados) // (1024 * 1024)} MB). Não criei nada.")  # fmt: skip
    if mime not in MIMES[midia["tipo"]]:
        raise _Recusa("Esse formato de arquivo eu não consigo subir. Manda em JPG, PNG ou MP4.")
    meta = fabrica(await token_do_usuario(session, usuario, cifrador))
    conta_ext = conta.conta_externa_id
    if midia["tipo"] == "video":
        video = await meta.subir_video(conta_ext, dados, mime, pend["nome"])
        feito["video_id"] = video["id"]
        spec = montar_spec(pend["referencia"]["spec"], video_id=video["id"],
                           miniatura=video["miniatura"], texto=pend.get("texto"))  # fmt: skip
    else:
        imagem = await meta.subir_imagem(conta_ext, dados)
        feito["image_hash"] = imagem["hash"]
        spec = montar_spec(pend["referencia"]["spec"], image_hash=imagem["hash"],
                           texto=pend.get("texto"))  # fmt: skip
    feito["criativo_id"] = await meta.criar_criativo(conta_ext, pend["nome"], spec)
    return await _anuncio(meta, conta, pend, feito)


async def _anuncio(meta, conta, pend, feito: dict) -> Saida:
    """Anúncio pausado com o criativo pronto, e a conferência."""
    feito["anuncio_id"] = await meta.criar_anuncio_pausado(
        conta.conta_externa_id, pend["conjunto"]["id"], feito["criativo_id"], pend["nome"]
    )
    lido = await meta.ler_anuncio(feito["anuncio_id"])
    feito["status_lido"] = lido.get("status")
    feito["automacoes_ligadas"] = ligadas = await _automacoes(meta, feito["anuncio_id"])
    feito["conferido"] = (lido.get("status") == "PAUSED"
                          and str(lido.get("adset_id")) == str(pend["conjunto"]["id"]))  # fmt: skip
    if not feito["conferido"]:
        log.error("anúncio criado diferente do pedido: %s", feito)
        return Saida([(f'Criei o anúncio "{pend["nome"]}", mas na conferência a Meta mostrou '
                      f"status {lido.get('status')}. Confere no Gerenciador antes de qualquer "
                      "coisa.")], link=("Ver no Gerenciador",
                                       _link(pend["conta_externa"], feito["anuncio_id"])))  # fmt: skip
    saida = _feito(pend, pend["conjunto"]["nome"], pend["nome"], feito["anuncio_id"])
    if ligadas:
        log.error("criativo saiu com automação da Meta ligada: %s", ligadas)
        saida.textos.append(aviso_automacoes(ligadas))
    return saida


async def _automacoes(meta, anuncio_id: str) -> list[str]:
    try:
        return await meta.automacoes_do_anuncio(anuncio_id)
    except Exception:  # noqa: BLE001 (a conferência não derruba um anúncio já criado)
        log.warning("não consegui conferir as automações do anúncio %s", anuncio_id)
        return []


def aviso_automacoes(ligadas: list[str]) -> str:
    return (f"Atenção: a Meta manteve ligado neste anúncio: {', '.join(ligadas)}. Eu pedi para "
            "desligar tudo; antes de ativar, desliga em Criativo Advantage+ no Gerenciador, "
            "senão a Meta mexe no criativo sem você escolher.")  # fmt: skip


def _mensagem_falha(e: Exception, feito: dict) -> str:
    motivo = ""
    if isinstance(e, ErroMeta):
        if feito.get("post_id") and e.codigo == 200:
            return f"Não consegui criar o anúncio e nada mudou na conta. {publicacao.SEM_ACESSO_AO_PERFIL}"
        if e.codigo in (10, 200, 294) or (e.codigo == 100 and e.subcodigo == 1487390):
            motivo = (" A Meta disse que seu Facebook não tem permissão de criar anúncios "
                      "nessa conta. Me pede o botão para conectar de novo e libere a "
                      "permissão de gerenciar anúncios.")  # fmt: skip
        else:
            motivo = f" A Meta respondeu: {str(e)[:200]}"
    if feito.get("criativo_id"):
        return ("Subi a mídia e montei o criativo, mas a Meta recusou criar o anúncio, então "
                f"nada ficou no conjunto e nada está ativo.{motivo}")  # fmt: skip
    return f"Não consegui criar o anúncio e nada mudou na conta.{motivo}"
