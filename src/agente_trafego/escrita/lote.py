"""Vários criativos de uma vez: o gestor manda até 50 fotos e vídeos seguidos e a IA sobe
todos como anúncios pausados, com uma confirmação só.

Conversa:
1. O WhatsApp entrega uma mensagem por arquivo. A resposta espera o gestor parar de
   mandar (canais/whatsapp/resposta.py) e chama `receber_lote` com todos de uma vez.
2. A IA propõe: conjunto (o de menor custo por resultado, o que a legenda citou, ou a
   divisão pedida: "divide entre X e Y", "fotos no X, vídeos no Y"), nomes no padrão da
   conta, texto e destino copiados do melhor anúncio de cada conjunto, e o conselho de
   ativar em levas. Botões: Confirmar, Ajustar e Cancelar.
3. Confirmado, grava uma linha em `acoes_executadas` por anúncio e sobe em segundo plano:
   primeiro todas as mídias (os vídeos ficam processando na Meta ao mesmo tempo), depois
   criativo e anúncio PAUSADO de cada um, com a mesma conferência do anúncio avulso. No
   fim, uma mensagem com o resultado.

Retomada: cada passo fica gravado na linha do anúncio. Se o servidor reiniciar no meio,
`retomar_lotes` continua de onde parou, sem repetir o que já foi criado e sem avisar
nada além do resultado final.
"""

import asyncio
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agente_trafego.db.conversa import obter_conversa, pendente_valido
from agente_trafego.db.leitura_decisao import montar_dados
from agente_trafego.db.models import (
    AcaoExecutada,
    ContaAnuncio,
    Conversa,
    DirecaoMensagem,
    Papel,
    StatusAcao,
    Usuario,
)
from agente_trafego.db.repositorios import registrar_mensagem
from agente_trafego.decisao.tipos import Tipo
from agente_trafego.escrita import publicacao
from agente_trafego.escrita.analise import (
    DIAS_ANALISE,
    Candidato,
    SpecInvalida,
    analisar_conjuntos,
    citados,
    cpa_da_conta,
    destino_legivel,
    insights,
    montar_spec,
    proximo_nome,
    rotulo,
)
from agente_trafego.escrita.comum import contas_ativas, deps, escrita_ativa, marcar, travar_conta
from agente_trafego.escrita.criativo import (
    DESLIGADA,
    LIMITE_BYTES,
    MIMES,
    SO_CONSULTA,
    _automacoes,
    _botao,
    _referencia,
)
from agente_trafego.grafos.comando.estado import Botao, Saida
from agente_trafego.grafos.comando.numeros import reais
from agente_trafego.integracoes.meta.cliente import ErroMeta
from agente_trafego.integracoes.meta.conexao import SemConexaoMeta, token_do_usuario

log = logging.getLogger(__name__)

CONFIRMAR, AJUSTAR, CANCELAR = "lote:confirmar", "lote:ajustar", "lote:cancelar"
BOTOES = [Botao(CONFIRMAR, "Confirmar"), Botao(AJUSTAR, "Ajustar"), Botao(CANCELAR, "Cancelar")]
MAXIMO = 50
LEVAS_A_PARTIR_DE = 4  # com 4 ou mais, ativar tudo junto dilui a verba
TIPO_ACAO = "criar_anuncio_lote"
ESPERA_VIDEOS = 900.0  # segundos para a Meta processar os vídeos do lote
VENCEU = ("Essa confirmação venceu (vale 15 minutos) e não criei nada. Me manda os arquivos "
          "de novo que eu refaço a proposta.")  # fmt: skip

_FOTO = re.compile(r"\b(fotos?|imagens?)\b", re.IGNORECASE)
_VIDEO = re.compile(r"\bv[ií]deos?\b", re.IGNORECASE)
_PARTES = re.compile(r"[,;.\n]|\s+e\s+(?=(?:as\s+|os\s+)?(?:fotos?|imagens?|v[ií]deos?)\b)",
                     re.IGNORECASE)  # fmt: skip


def _plural(n: int, um: str, varios: str) -> str:
    return f"{n} {um if n == 1 else varios}"


def _contagem(midias: list[dict]) -> str:
    fotos = sum(1 for m in midias if m["tipo"] == "image")
    posts = sum(1 for m in midias if m["tipo"] == "post")
    videos = len(midias) - fotos - posts
    partes = [p for p in (_plural(fotos, "foto", "fotos") if fotos else "",
                          _plural(videos, "vídeo", "vídeos") if videos else "",
                          _plural(posts, "post do Instagram", "posts do Instagram")
                          if posts else "") if p]  # fmt: skip
    return " e ".join(partes)


def em_andamento(conversa: Conversa, texto: str, agora: datetime) -> bool:
    pend = pendente_valido(conversa, agora)
    if texto.startswith("lote:"):
        return True
    return bool(pend and pend.get("tipo") == "lote"
                and pend.get("etapa") in ("conta", "confirmar", "ajustar"))  # fmt: skip


def distribuir(texto: str | None, conjuntos: list[tuple[str, str]]) -> dict[str, list[str]] | None:
    """Como o gestor quer dividir: {"image": [ids], "video": [ids]}, ou None se ele não
    citou conjunto. "fotos no X, vídeos no Y" separa por tipo; "divide entre X e Y" ou
    só "no X" vale para todos."""
    if not texto:
        return None
    por_tipo: dict[str, list[str]] = {}
    for parte in _PARTES.split(texto):
        if not parte or not (_FOTO.search(parte) or _VIDEO.search(parte)):
            continue
        alvo = citados(conjuntos, _VIDEO.sub(" ", _FOTO.sub(" ", parte)))
        if len(alvo) != 1:
            continue
        if _FOTO.search(parte):
            por_tipo["image"] = alvo
        if _VIDEO.search(parte):
            por_tipo["video"] = alvo
    if por_tipo:
        return por_tipo
    achados: list[str] = []
    for parte in re.split(r",|;|\n|\s+e\s+", texto):
        alvo = citados(conjuntos, parte)
        if len(alvo) == 1 and alvo[0] not in achados:
            achados.append(alvo[0])
    return {"image": achados, "video": achados} if achados else None


# --- 1. o lote chega ---


async def receber_lote(
    session: AsyncSession,
    usuario: Usuario,
    *,
    midias: list[dict[str, Any]],
    legenda: str | None,
    agora: datetime,
    ctx,
) -> Saida:
    """`midias`: [{"id", "tipo" (image ou video), "mime"}], na ordem em que chegaram."""
    if not escrita_ativa(ctx):
        return Saida([DESLIGADA])
    if usuario.papel == Papel.ASSISTENTE:
        return Saida([SO_CONSULTA])
    validas = [m for m in midias
               if (m.get("tipo") in MIMES and m.get("id"))
               or (m.get("tipo") == "post" and m.get("shortcode"))]  # fmt: skip
    if not validas:
        return Saida(["Por aqui eu recebo foto ou vídeo para subir como anúncio."])
    contas = await contas_ativas(session, usuario)
    if not contas:
        return Saida([(f"Recebi {_contagem(validas)}, mas não achei nenhuma conta ativa no seu "
                       "Facebook para subir.")])  # fmt: skip
    conversa = await obter_conversa(session, usuario)
    pend: dict[str, Any] = {"tipo": "lote", "chave": uuid.uuid4().hex, "midias": validas[:MAXIMO],
                            "excedentes": max(len(validas) - MAXIMO, 0),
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
        marcar(conversa, pend, agora)
        lista = "\n".join(f"{i}. {c.nome}" for i, c in enumerate(opcoes, 1))
        return Saida([f"Recebi {_contagem(pend['midias'])}. Em qual conta eu subo?\n{lista}"])
    return await _propor(session, usuario, conversa, pend, conta, agora, ctx)


# --- 2. a proposta ---


async def _propor(session, usuario, conversa, pend, conta: ContaAnuncio, agora, ctx,
                  termos: str | None = None) -> Saida:  # fmt: skip
    dados, _ = await montar_dados(session, conta, agora=agora)
    todos = analisar_conjuntos(dados)
    if not todos:
        marcar(conversa, None, agora)
        return Saida([(f"Não achei conjunto ativo na {conta.nome} para receber os criativos. "
                       "Por enquanto eu subo anúncio só em conjunto que já está rodando.")])  # fmt: skip
    cifrador, fabrica = deps(ctx)
    try:
        meta = fabrica(await token_do_usuario(session, usuario, cifrador))
    except SemConexaoMeta:
        return Saida(["Seu acesso ao Facebook venceu. Me pede o botão para conectar de novo."])
    texto_alvo = termos if termos is not None else pend["legenda"]
    por_id = {c.conjunto.id: c for c in todos}
    divisao = distribuir(texto_alvo, [(c.conjunto.id, c.conjunto.nome) for c in todos])
    refs: dict[str, tuple[dict, dict]] = {}
    padrao: str | None = None
    tipos = {m["tipo"] for m in pend["midias"]}
    so_posts = tipos == {"post"}  # referência que já é post só serve para post
    if divisao is None or any(not divisao.get(t) for t in tipos):
        # Sem divisão pedida (ou faltou um tipo): o melhor conjunto que dá para copiar,
        # entre os citados na legenda se ela citou campanha ou conjunto.
        for c in analisar_conjuntos(dados, texto_alvo)[:3]:
            ref = await _referencia(meta, c, post=so_posts)
            if ref:
                padrao, refs[c.conjunto.id] = c.conjunto.id, ref
                break
        if padrao is None:
            marcar(conversa, None, agora)
            return Saida([("Os anúncios dos melhores conjuntos dessa conta são carrossel, "
                           "catálogo ou publicação impulsionada, e esses eu ainda não sei "
                           "copiar. Não criei nada.")])  # fmt: skip
    destino = {t: list((divisao or {}).get(t) or [padrao]) for t in tipos}
    for ids in destino.values():
        for cid in ids:
            if cid in refs:
                continue
            ref = await _referencia(meta, por_id[cid], post=so_posts)
            if ref is None:
                marcar(conversa, None, agora)
                return Saida([(f'Os anúncios do conjunto "{por_id[cid].conjunto.nome}" são '
                               "carrossel, catálogo ou publicação impulsionada, e esses eu "
                               "ainda não sei copiar. Escolhe outro conjunto.")])  # fmt: skip
            refs[cid] = ref
    nomes_conta = [o.nome for o in dados.objetos if o.tipo == Tipo.ANUNCIO]
    nomes_conj = {cid: [o.nome for o in dados.filhos(cid)] for cid in refs}
    giro = dict.fromkeys(destino, 0)
    itens = []
    for m in pend["midias"]:
        ids = destino[m["tipo"]]
        cid = ids[giro[m["tipo"]] % len(ids)]
        giro[m["tipo"]] += 1
        nome = proximo_nome(nomes_conta, nomes_conj[cid], m["tipo"], dados.hoje)
        nomes_conta.append(nome)
        nomes_conj[cid].append(nome)
        itens.append({"midia": m, "conjunto_id": cid, "nome": nome})
    fora: list[str] = []
    for item in [i for i in itens if i["midia"]["tipo"] == "post"]:
        try:
            item["post"] = await publicacao.localizar(meta, refs[item["conjunto_id"]][1],
                                                      item["midia"]["shortcode"])  # fmt: skip
        except publicacao.PostIndisponivel as e:
            if str(e) == publicacao.SEM_PERMISSAO:
                marcar(conversa, None, agora)
                return Saida(e.textos)
            fora.append(item["midia"]["url"])
            itens.remove(item)
    primeiro = next((i for i in itens if i.get("post")), None)
    if primeiro:  # o acesso ao perfil é o mesmo para todos os posts da conta
        try:
            await publicacao.conferir(meta, conta.conta_externa_id, conta.nome,
                                      refs[primeiro["conjunto_id"]][1], primeiro["post"])  # fmt: skip
        except publicacao.PostIndisponivel as e:
            marcar(conversa, None, agora)
            return Saida(e.textos)
    if not itens:
        marcar(conversa, None, agora)
        return Saida([("Não achei nenhum desses posts no perfil do Instagram que a conta usa "
                       "nos anúncios, ou a Meta não deixa eles virarem anúncio. Não criei "
                       "nada.")])  # fmt: skip
    pend["fora"] = fora
    ordem = list(dict.fromkeys(i["conjunto_id"] for i in itens))  # na ordem do lote
    pend.update(
        etapa="confirmar", conta_id=str(conta.id), conta_externa=conta.conta_externa_id,
        itens=itens,
        conjuntos={cid: {"nome": por_id[cid].conjunto.nome,
                         "referencia": {**ref[0], "spec": ref[1]}} for cid in ordem for ref in [refs[cid]]},
    )  # fmt: skip
    conversa.ultima_conta_id = conta.id
    textos = _textos(pend, [por_id[cid] for cid in ordem], dados.evento_conversao,
                     cpa_da_conta(dados), conta)  # fmt: skip
    marcar(conversa, pend, agora)
    return Saida(textos, botoes=BOTOES)


def _textos(pend, candidatos: list[Candidato], evento, cpa_conta, conta) -> list[str]:
    itens = pend["itens"]
    n = len(itens)
    onde = f" na {conta.nome}" if pend.pop("conta_pela_conversa", False) else ""
    abre = f"Recebi {_contagem(pend['midias'])}."
    if pend.get("fora"):
        n_fora = len(pend["fora"])
        abre += (f" {_plural(n_fora, 'post ficou', 'posts ficaram')} de fora: não "
                 f"{'está' if n_fora == 1 else 'estão'} no perfil do Instagram da conta ou a "
                 "Meta não deixa virar anúncio.")  # fmt: skip
    if pend.get("excedentes"):
        abre += (f" Você mandou {n + pend['excedentes']}; subo os primeiros {MAXIMO} neste "
                 "lote e o resto você me manda depois.")  # fmt: skip
    if len(candidatos) == 1:
        c = candidatos[0]
        campanha = f', da campanha "{c.campanha.nome}"' if c.campanha else ""
        abre += f' Sugiro subir{onde} {"todos " if n > 1 else ""}no conjunto "{c.conjunto.nome}"{campanha}.'
        if c.cpa is not None:
            media = f", contra {reais(cpa_conta)} na média da conta" if cpa_conta else ""
            abre += (f" É o de menor custo por {rotulo(evento)} nos últimos {DIAS_ANALISE} "
                     f"dias: {reais(c.cpa)} (custo por resultado){media}.")  # fmt: skip
    else:
        partes = []
        for c in candidatos:
            q = sum(1 for i in itens if i["conjunto_id"] == c.conjunto.id)
            custo = f" (custo por resultado de {reais(c.cpa)})" if c.cpa is not None else ""
            partes.append(f'{q} no "{c.conjunto.nome}"{custo}')
        abre += f" Divido assim{onde}: " + ", ".join(partes) + "."
    if n >= LEVAS_A_PARTIR_DE:
        ativos = sum(len(c.anuncios_ativos) for c in candidatos)
        hoje = (f"Hoje {'o conjunto tem' if len(candidatos) == 1 else 'esses conjuntos têm'} "
                f"{_plural(ativos, 'anúncio ativo', 'anúncios ativos')}. ")  # fmt: skip
        meio = (f"{hoje}Ativar os {n} de uma vez divide a verba e nenhum sai do aprendizado. "
                "Sugiro ativar em levas de 4 a 6 e trocar os piores a cada 3 ou 4 dias. Quando "
                "ativar uma leva, me pergunta que eu digo quais seguram e quais pausar.")  # fmt: skip
    else:
        meio = insights(candidatos[0], evento)
    ref = next(iter(pend["conjuntos"].values()))["referencia"]
    if all(i["midia"]["tipo"] == "post" for i in itens):
        texto = "a legenda de cada post"
    elif pend.get("texto"):
        texto = f'"{pend["texto"][:200]}"'
    elif len(candidatos) == 1:
        texto = f'o mesmo do "{ref["nome"]}", o anúncio que mais traz resultado nesse conjunto'
    else:
        texto = "o mesmo do anúncio que mais traz resultado em cada conjunto"
    nomes = itens[0]["nome"] if n == 1 else f"{itens[0]['nome']} até {itens[-1]['nome']}"
    fecha = (f"Vou criar assim, {'todos pausados' if n > 1 else 'pausado'}:\n"
             f"{'Nomes' if n > 1 else 'Nome'}: {nomes}\nTexto: {texto}\n"
             f"Destino: {destino_legivel(ref['spec'])}{_botao(ref['spec'])}\nConfirma?")  # fmt: skip
    return [abre, meio, fecha]


# --- 3. as respostas do gestor ---


async def responder(
    session: AsyncSession, usuario: Usuario, texto: str, *, agora: datetime, ctx
) -> Saida | None:
    conversa = await obter_conversa(session, usuario)
    pend = pendente_valido(conversa, agora)
    if not pend or pend.get("tipo") != "lote":
        return Saida([VENCEU]) if texto.startswith("lote:") else None
    etapa = pend.get("etapa")
    if etapa == "subindo":
        if texto == CONFIRMAR:
            return Saida(["Já estou subindo esse lote. Te aviso aqui quando terminar."])
        return None if not texto.startswith("lote:") else Saida([VENCEU])
    if texto == CANCELAR:
        marcar(conversa, None, agora)
        return Saida(["Cancelado, não subi nada."])
    if etapa == "conta":
        return await _escolher_conta(session, usuario, conversa, pend, texto, agora, ctx)
    if texto == CONFIRMAR and etapa in ("confirmar", "ajustar"):
        return await iniciar(session, usuario, conversa, pend, agora=agora, ctx=ctx)
    if texto == AJUSTAR:
        pend["etapa"] = "ajustar"
        marcar(conversa, pend, agora)
        return Saida([("O que muda? Me manda o texto novo para todos, o conjunto onde prefere "
                       "subir, \"divide entre X e Y\" ou \"fotos no X, vídeos no Y\".")])  # fmt: skip
    if etapa == "ajustar" and not texto.rstrip().endswith("?"):
        return await _ajustar(session, usuario, conversa, pend, texto, agora, ctx)
    marcar(conversa, None, agora)  # mudou de assunto: a proposta fica para trás
    return None


async def _conta(session, usuario, conta_id) -> ContaAnuncio | None:
    return next((c for c in await contas_ativas(session, usuario) if str(c.id) == conta_id),
                None)  # fmt: skip


async def _escolher_conta(session, usuario, conversa, pend, texto, agora, ctx) -> Saida | None:
    opcoes = pend.get("opcoes") or []
    t = texto.strip().rstrip(".")
    if t.isdigit() and 1 <= int(t) <= len(opcoes):
        escolha = opcoes[int(t) - 1]["id"]
    else:
        achadas = citados([(o["id"], o["nome"]) for o in opcoes], texto)
        escolha = achadas[0] if len(achadas) == 1 else None
    conta = await _conta(session, usuario, escolha)
    if conta is None:
        marcar(conversa, None, agora)
        return None
    return await _propor(session, usuario, conversa, pend, conta, agora, ctx)


async def _ajustar(session, usuario, conversa, pend, texto, agora, ctx) -> Saida:
    conta = await _conta(session, usuario, pend["conta_id"])
    if conta is None:
        marcar(conversa, None, agora)
        return Saida(["Você não tem mais acesso a essa conta, então não subi nada."])
    dados, _ = await montar_dados(session, conta, agora=agora)
    conjuntos = [(o.id, o.nome) for o in dados.objetos if o.tipo == Tipo.CONJUNTO and o.ativo]
    if distribuir(texto, conjuntos):
        return await _propor(session, usuario, conversa, pend, conta, agora, ctx, termos=texto)
    if len(texto.strip()) < 10:
        return Saida([("Não achei esse conjunto entre os ativos. Me manda o nome como aparece "
                       "no Gerenciador, ou o texto novo dos anúncios.")])  # fmt: skip
    pend["texto"] = texto.strip()
    pend["etapa"] = "confirmar"
    marcar(conversa, pend, agora)
    n = len(pend["itens"])
    return Saida([(f'Troquei o texto {"dos " + str(n) + " anúncios" if n > 1 else "do anúncio"}. '
                   f'Fica assim, pausado:\nTexto: "{pend["texto"][:200]}"\nConfirma?')],
                 botoes=BOTOES)  # fmt: skip


# --- 4. a execução ---


async def iniciar(session, usuario, conversa, pend, *, agora, ctx) -> Saida:
    """Grava uma linha por anúncio e dispara o envio em segundo plano."""
    if not escrita_ativa(ctx):
        marcar(conversa, None, agora)
        return Saida([DESLIGADA])
    if usuario.papel == Papel.ASSISTENTE:
        marcar(conversa, None, agora)
        return Saida([SO_CONSULTA])
    conta = await _conta(session, usuario, pend["conta_id"])
    if conta is None:
        marcar(conversa, None, agora)
        return Saida([("Você não tem mais acesso a essa conta, ou ela não está ativa. Não criei "
                      "nada.")])  # fmt: skip
    ja = await session.scalar(select(AcaoExecutada.id).where(
        AcaoExecutada.chave_idempotencia.like(f"{pend['chave']}:%")).limit(1))  # fmt: skip
    if ja is not None:
        return Saida(["Já estou subindo esse lote. Te aviso aqui quando terminar."])
    total = len(pend["itens"])
    for i, item in enumerate(pend["itens"]):
        conj = pend["conjuntos"][item["conjunto_id"]]
        session.add(AcaoExecutada(
            organizacao_id=usuario.organizacao_id, chave_idempotencia=f"{pend['chave']}:{i:02d}",
            conta_id=conta.id, tipo=TIPO_ACAO, origem="comando", pedido_por=usuario.id,
            pedido={"lote": pend["chave"], "indice": i, "total": total, "midia": item["midia"],
                    "conjunto": {"id": item["conjunto_id"], "nome": conj["nome"]},
                    "referencia": conj["referencia"], "nome": item["nome"],
                    "texto": pend.get("texto"), "post": item.get("post")},
            estado_antes={"conjunto_id": item["conjunto_id"]}, estado_depois={},
            status=StatusAcao.EM_ANDAMENTO,
        ))  # fmt: skip
    await session.flush()
    pend["etapa"] = "subindo"
    marcar(conversa, pend, agora, validade=timedelta(hours=2))
    disparar(pend["chave"], ctx)
    videos = sum(1 for i in pend["itens"] if i["midia"]["tipo"] == "video")
    aviso = " Os vídeos a Meta precisa processar, leva uns minutos." if videos else ""
    return Saida([(f"Subindo {'os ' + str(total) if total > 1 else 'o anúncio'}.{aviso} Te aviso "
                  "aqui quando terminar.")])  # fmt: skip


def disparar(chave: str, ctx) -> None:
    """Envio em segundo plano, depois que a confirmação for gravada (os testes trocam)."""
    asyncio.create_task(subir_lote(chave, whatsapp=ctx.whatsapp, cifrador=ctx.cifrador,
                                   fabrica=ctx.fabrica, esperar_gravacao=True))  # fmt: skip


async def subir_lote(chave: str, *, whatsapp=None, cifrador=None, fabrica=None,
                     sessionmaker=None, esperar_gravacao: bool = False) -> None:  # fmt: skip
    """Sobe o lote numa sessão própria e manda o resultado ao gestor."""
    from agente_trafego.canais.whatsapp.cliente import get_whatsapp
    from agente_trafego.db.session import get_sessionmaker
    from agente_trafego.integracoes.meta.cliente import get_fabrica_meta
    from agente_trafego.seguranca.cripto import get_cifrador

    sessionmaker = sessionmaker or get_sessionmaker()
    whatsapp = whatsapp or get_whatsapp()
    try:
        async with sessionmaker() as session:
            for _ in range(60 if esperar_gravacao else 1):  # a confirmação pode não ter gravado
                if await _linhas(session, chave):
                    break
                await asyncio.sleep(1)
            texto, link, usuario = await processar_lote(
                session, chave, whatsapp=whatsapp, cifrador=cifrador or get_cifrador(),
                fabrica=fabrica or get_fabrica_meta())  # fmt: skip
            if usuario is not None and texto:
                await _avisar(session, whatsapp, usuario, texto, link)
                conversa = await obter_conversa(session, usuario)
                if (conversa.pendente or {}).get("chave") == chave:
                    marcar(conversa, None, datetime.now(UTC))
            await session.commit()
    except Exception:
        log.exception("falha ao subir o lote %s", chave)


async def _avisar(session, whatsapp, usuario: Usuario, texto: str, link) -> None:
    if link and hasattr(whatsapp, "enviar_link"):
        ids = await whatsapp.enviar_link(usuario.telefone_whatsapp, texto, link[0], link[1], None)
    else:
        ids = await whatsapp.enviar_texto(usuario.telefone_whatsapp, texto)
    for wa_id in ids or []:
        await registrar_mensagem(session, organizacao_id=usuario.organizacao_id,
                                 usuario_id=usuario.id, wa_message_id=wa_id,
                                 direcao=DirecaoMensagem.SAIDA, tipo="text", conteudo=texto)  # fmt: skip


async def _linhas(session, chave: str) -> list[AcaoExecutada]:
    return list(await session.scalars(
        select(AcaoExecutada).where(AcaoExecutada.chave_idempotencia.like(f"{chave}:%"))
        .order_by(AcaoExecutada.chave_idempotencia)
    ))  # fmt: skip


class _Recusa(Exception):
    """Motivo conhecido para não subir um arquivo, já escrito para o gestor."""


def _quem(acao: AcaoExecutada) -> str:
    p = acao.pedido
    qual = {"video": "o vídeo", "post": "o post"}.get(p["midia"]["tipo"], "a foto")
    return f"{qual} {p['indice'] + 1}"


def _falhou(acao: AcaoExecutada, e: Exception) -> None:
    if isinstance(e, _Recusa):
        acao.status, motivo = StatusAcao.BLOQUEADA, str(e)
    else:
        feito = acao.estado_depois or {}
        acao.status = StatusAcao.PARCIAL if feito.get("criativo_id") else StatusAcao.FALHOU
        motivo = "a Meta recusou" if isinstance(e, ErroMeta) else "deu erro ao subir"
        if isinstance(e, ErroMeta) and e.codigo in (10, 200, 294):
            motivo = "seu Facebook não tem permissão de criar anúncios nessa conta"
            if e.codigo == 200 and (acao.pedido or {}).get("midia", {}).get("tipo") == "post":
                motivo = "o perfil do Instagram do cliente não está liberado para você anunciar"
    acao.erro = str(e)[:2000]
    acao.estado_depois = {**(acao.estado_depois or {}), "motivo": motivo}


async def processar_lote(session, chave: str, *, whatsapp, cifrador, fabrica,
                         espera_videos: float = ESPERA_VIDEOS, dormir=asyncio.sleep):  # fmt: skip
    """Executa o que falta do lote. Devolve (texto do resultado, link, usuário)."""
    linhas = await _linhas(session, chave)
    if not linhas:
        return None, None, None
    usuario = await session.get(Usuario, linhas[0].pedido_por)
    conta = await session.get(ContaAnuncio, linhas[0].conta_id)
    if usuario is None or conta is None:
        return None, None, None
    pendentes = [a for a in linhas if a.status == StatusAcao.EM_ANDAMENTO]
    if pendentes:
        try:
            meta = fabrica(await token_do_usuario(session, usuario, cifrador))
        except SemConexaoMeta:
            for a in pendentes:
                _falhou(a, _Recusa("seu acesso ao Facebook venceu"))
            await session.commit()
            return _resultado(linhas, conta), None, usuario
        await _subir_midias(session, conta, pendentes, meta, whatsapp)
        await _esperar_videos(session, pendentes, meta, espera_videos, dormir)
        for a in pendentes:
            if a.status == StatusAcao.EM_ANDAMENTO:
                await _criar(session, conta, a, meta)
    conjuntos = {a.pedido["conjunto"]["id"] for a in linhas}
    link = None
    if len(conjuntos) == 1:
        link = ("Ver no Gerenciador", ("https://adsmanager.facebook.com/adsmanager/manage/ads?"
                f"act={conta.conta_externa_id}&selected_adset_ids={next(iter(conjuntos))}"))  # fmt: skip
    return _resultado(linhas, conta), link, usuario


async def _subir_midias(session, conta, pendentes, meta, whatsapp) -> None:
    for a in pendentes:
        feito = dict(a.estado_depois or {})
        midia = a.pedido["midia"]
        if (a.status != StatusAcao.EM_ANDAMENTO or feito.get("image_hash")
                or feito.get("video_id") or midia["tipo"] == "post"):  # fmt: skip
            continue
        try:
            dados, mime = await whatsapp.baixar_midia(midia["id"])
            mime = (mime or midia.get("mime") or "").split(";")[0].strip()
            if len(dados) > LIMITE_BYTES[midia["tipo"]]:
                raise _Recusa(f"passou de {LIMITE_BYTES[midia['tipo']] // (1024 * 1024)} MB")
            if mime not in MIMES[midia["tipo"]]:
                raise _Recusa("formato que a Meta não aceita, manda em JPG, PNG ou MP4")
            if midia["tipo"] == "video":
                feito["video_id"] = await meta.iniciar_video(conta.conta_externa_id, dados, mime,
                                                             a.pedido["nome"])  # fmt: skip
            else:
                feito["image_hash"] = (await meta.subir_imagem(conta.conta_externa_id, dados))[
                    "hash"
                ]
            a.estado_depois = feito
        except Exception as e:  # noqa: BLE001 (um arquivo ruim não derruba o lote)
            log.warning("lote: arquivo %s não subiu: %s", a.chave_idempotencia, e)
            _falhou(a, e)
        await session.commit()


async def _esperar_videos(session, pendentes, meta, espera: float, dormir) -> None:
    """Os vídeos processam na Meta ao mesmo tempo; espera todos juntos."""
    esperado = 0.0
    while True:
        faltam = [a for a in pendentes if a.status == StatusAcao.EM_ANDAMENTO
                  and (a.estado_depois or {}).get("video_id")
                  and not (a.estado_depois or {}).get("miniatura")]  # fmt: skip
        if not faltam:
            return
        for a in faltam:
            try:
                v = await meta.estado_video(a.estado_depois["video_id"])
            except ErroMeta:
                continue
            if v.get("pronto"):
                a.estado_depois = {**a.estado_depois, "miniatura": v["miniatura"]}
            elif v.get("erro"):
                _falhou(a, _Recusa("a Meta não conseguiu processar o vídeo"))
        await session.commit()
        if esperado >= espera:
            for a in faltam:
                if a.status == StatusAcao.EM_ANDAMENTO and not a.estado_depois.get("miniatura"):
                    _falhou(a, _Recusa("a Meta demorou demais para processar o vídeo"))
            await session.commit()
            return
        await dormir(10)
        esperado += 10


async def _criar(session, conta, a: AcaoExecutada, meta) -> None:
    p, feito = a.pedido, dict(a.estado_depois or {})
    await travar_conta(session, conta)  # uma ação por vez na conta
    try:
        if not feito.get("criativo_id") and p["midia"]["tipo"] == "post":
            campos = publicacao.campos_do_criativo(p["referencia"]["spec"], p["post"])
            feito["criativo_id"] = await meta.criar_criativo(
                conta.conta_externa_id, p["nome"], None, campos=campos
            )
            a.estado_depois = dict(feito)
            await session.commit()
            await travar_conta(session, conta)
        if not feito.get("criativo_id"):
            spec = montar_spec(p["referencia"]["spec"], image_hash=feito.get("image_hash"),
                               video_id=feito.get("video_id"), miniatura=feito.get("miniatura"),
                               texto=p.get("texto"))  # fmt: skip
            feito["criativo_id"] = await meta.criar_criativo(
                conta.conta_externa_id, p["nome"], spec
            )
            a.estado_depois = dict(feito)
            await session.commit()
            await travar_conta(session, conta)
        feito["anuncio_id"] = await meta.criar_anuncio_pausado(
            conta.conta_externa_id, p["conjunto"]["id"], feito["criativo_id"], p["nome"])  # fmt: skip
        a.objeto_externo_id = feito["anuncio_id"]
        a.estado_depois = dict(feito)
        await session.commit()
        lido = await meta.ler_anuncio(feito["anuncio_id"])
        feito["status_lido"] = lido.get("status")
        feito["automacoes_ligadas"] = await _automacoes(meta, feito["anuncio_id"])
        feito["conferido"] = (lido.get("status") == "PAUSED"
                              and str(lido.get("adset_id")) == str(p["conjunto"]["id"]))  # fmt: skip
        a.status = StatusAcao.OK if feito["conferido"] else StatusAcao.DIVERGENTE
        a.estado_depois = feito
    except SpecInvalida as e:
        _falhou(a, _Recusa(str(e)))
    except Exception as e:  # noqa: BLE001
        log.warning("lote: anúncio %s não foi criado: %s", a.chave_idempotencia, e)
        a.estado_depois = feito
        _falhou(a, e)
    await session.commit()


def _resultado(linhas: list[AcaoExecutada], conta: ContaAnuncio) -> str:
    total = len(linhas)
    ok = [a for a in linhas if a.status in (StatusAcao.OK, StatusAcao.DIVERGENTE)]
    falhas = [a for a in linhas if a not in ok]
    if not ok:
        texto = (f"Não consegui subir {'nenhum dos ' + str(total) if total > 1 else 'o anúncio'}"
                 " e nada mudou na conta.")  # fmt: skip
    else:
        por_conj: dict[str, int] = {}
        for a in ok:
            nome = a.pedido["conjunto"]["nome"]
            por_conj[nome] = por_conj.get(nome, 0) + 1
        if len(por_conj) == 1:
            onde = f'no conjunto "{next(iter(por_conj))}"'
        else:
            onde = "assim: " + ", ".join(f'{q} no "{n}"' for n, q in por_conj.items())
        quantos = (
            f"{len(ok)} de {total}"
            if falhas
            else ("os " + str(total) if total > 1 else "o anúncio")
        )
        texto = (f"Subi {quantos} no seu gerenciador, {'todos pausados' if len(ok) > 1 else 'pausado'}, "
                 f"{onde}.")  # fmt: skip
    if falhas:
        lista = [f"{_quem(a)} ({(a.estado_depois or {}).get('motivo', 'deu erro')})"
                 for a in falhas[:5]]  # fmt: skip
        resto = f" e mais {len(falhas) - 5}" if len(falhas) > 5 else ""
        quem = "Ficou de fora" if len(falhas) == 1 else f"{len(falhas)} ficaram de fora"
        texto += f" {quem}: {', '.join(lista)}{resto}."
    divergentes = [a for a in ok if a.status == StatusAcao.DIVERGENTE]
    if divergentes:
        texto += (f" Na conferência, {_plural(len(divergentes), 'anúncio voltou', 'anúncios voltaram')}"
                  " com status diferente de pausado: confere no Gerenciador antes de tudo.")  # fmt: skip
    ligadas = sorted(
        {x for a in ok for x in (a.estado_depois or {}).get("automacoes_ligadas") or []}
    )
    if ligadas:
        texto += (f" A Meta manteve ligado em alguns: {', '.join(ligadas)}. Desliga em Criativo "
                  "Advantage+ antes de ativar.")  # fmt: skip
    if len(ok) >= LEVAS_A_PARTIR_DE:
        texto += " Lembra de ativar em levas de 4 a 6."
    return texto


async def retomar_lotes(*, espera: float = 150, janela=timedelta(hours=6),
                        sessionmaker=None, **deps_) -> None:  # fmt: skip
    """Ao subir o servidor: termina os lotes que um reinício interrompeu.

    Espera o servidor antigo ter tido tempo de desligar (até 2 minutos) antes de olhar,
    para dois servidores nunca subirem o mesmo lote."""
    from agente_trafego.db.session import get_sessionmaker

    await asyncio.sleep(espera)
    sessionmaker = sessionmaker or get_sessionmaker()
    try:
        async with sessionmaker() as session:
            chaves = sorted({c.rsplit(":", 1)[0] for c in await session.scalars(
                select(AcaoExecutada.chave_idempotencia).where(
                    AcaoExecutada.tipo == TIPO_ACAO,
                    AcaoExecutada.status == StatusAcao.EM_ANDAMENTO,
                    AcaoExecutada.criado_em > datetime.now(UTC) - janela,
                ))})  # fmt: skip
    except Exception:
        log.exception("não consegui procurar lotes pendentes")
        return
    for chave in chaves:
        log.info("retomando lote %s", chave)
        await subir_lote(chave, sessionmaker=sessionmaker, **deps_)
