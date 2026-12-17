"""Nós `resolver_contas`, `checar_permissao` e `esclarecer` (seções 7.1 e 7.2). Sem LLM.

1. Conta: o código que o LLM escolheu (c1, c2...) vira a conta da lista do gestor. Sem
   código, vale a última conta da conversa; com uma conta só, vale ela; senão, pergunta.
2. Permissão: o gestor só enxerga as contas de `contas_visiveis`. Se citou uma conta de
   fora dessa lista, recebe a negativa clara, sem dizer o que existe na conta de outro.
3. Objeto: o nome citado é procurado na conta (campanha, conjunto ou anúncio). Vários
   parecidos viram pergunta com até 3 botões.
"""

import unicodedata

from sqlalchemy import select

from agente_trafego.db.conversa import marcar_pendente
from agente_trafego.db.models import ContaAnuncio, ObjetoAnuncio
from agente_trafego.grafos.comando.estado import Botao, EstadoComando, Saida
from agente_trafego.grafos.comando.pedido import TIPOS_COM_CONTA, TipoPedido
from agente_trafego.grafos.comando.textos import QUAL_CONTA, SEM_CONTAS

TIPOS_OBJETO = {"campanha": "campanha", "conjunto": "conjunto", "anuncio": "anúncio"}
MAX_OPCOES = 3


def normalizar(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return " ".join(sem_acento.lower().split())


def _codigo(estado: EstadoComando, conta: ContaAnuncio) -> str:
    return f"c{estado['contas'].index(conta) + 1}"


def _por_codigo(estado: EstadoComando, codigo: str | None) -> ContaAnuncio | None:
    if not codigo:
        return None
    codigo = codigo.strip().lower()
    for i, c in enumerate(estado["contas"], 1):
        if codigo in (f"c{i}", normalizar(c.nome)):
            return c
    return None


async def _conta_de_outro(estado: EstadoComando, citada: str) -> bool:
    """A conta citada existe na organização, mas o gestor não enxerga."""
    alvo = normalizar(citada)
    visiveis = {c.id for c in estado["contas"]}
    contas = await estado["session"].scalars(
        select(ContaAnuncio).where(ContaAnuncio.organizacao_id == estado["usuario"].organizacao_id)
    )
    return any(
        c.id not in visiveis and (alvo in normalizar(c.nome) or normalizar(c.nome) in alvo)
        for c in contas
    )


def _pergunta(estado: EstadoComando, texto: str, opcoes: list[dict]) -> dict:
    """Guarda a pergunta para a próxima mensagem poder respondê-la com botão ou número."""
    pedido = estado["pedido"]
    marcar_pendente(
        estado["conversa"],
        {
            "tipo": "esclarecer",
            "pedido": pedido.model_dump(mode="json"),
            "opcoes": opcoes,
            "texto_original": estado["texto"],
        },
        estado["agora"],
    )
    # Botão só quando os nomes cabem inteiros (20 caracteres): nome cortado confunde.
    if len(opcoes) <= MAX_OPCOES and all(len(o["rotulo"]) <= 20 for o in opcoes):
        botoes = [Botao(f"opcao:{i}", o["rotulo"][:20]) for i, o in enumerate(opcoes)]
        return {"saida": Saida([texto], botoes)}
    lista = "\n".join(f"{i}. {o['rotulo']}" for i, o in enumerate(opcoes, 1))
    return {"saida": Saida([f"{texto}\n{lista}\n\nResponda com o número."])}


async def resolver(estado: EstadoComando) -> dict:
    pedido = estado["pedido"]
    contas = estado["contas"]
    precisa_conta = pedido.tipo in TIPOS_COM_CONTA
    if not contas and (precisa_conta or pedido.tipo == TipoPedido.VISAO_GERAL):
        return {"saida": Saida([SEM_CONTAS])}

    conta = _por_codigo(estado, pedido.conta)
    if conta is None and pedido.conta_citada:
        if await _conta_de_outro(estado, pedido.conta_citada):
            return {"saida": Saida([
                (f"Você não tem acesso à conta \"{pedido.conta_citada}\". Se ela deveria estar "
                "com você, peça ao admin da sua agência para incluir na sua carteira.")
            ])}  # fmt: skip
        if precisa_conta:
            opcoes = [{"rotulo": c.nome, "conta": _codigo(estado, c)} for c in contas]
            return _pergunta(
                estado, f"Não achei \"{pedido.conta_citada}\" entre as suas contas. Qual delas?",
                opcoes,
            )  # fmt: skip
    if conta is None and precisa_conta:
        ultima = estado["conversa"].ultima_conta_id
        conta = next((c for c in contas if c.id == ultima), None) if ultima else None
        if conta is None and len(contas) == 1:
            conta = contas[0]
        if conta is None:
            opcoes = [{"rotulo": c.nome, "conta": _codigo(estado, c)} for c in contas]
            return _pergunta(estado, QUAL_CONTA, opcoes)
    if conta is not None:
        estado["conversa"].ultima_conta_id = conta.id

    objeto = None
    if conta is not None and pedido.objeto:
        achados = await _buscar_objetos(estado, conta, pedido.objeto, pedido.tipo)
        if not achados:
            return {"saida": Saida([
                (f"Não achei \"{pedido.objeto}\" na conta {conta.nome}. Pode me mandar o nome "
                "como aparece no Gerenciador?")
            ])}  # fmt: skip
        if len(achados) > 1:
            opcoes = [{"rotulo": f"{TIPOS_OBJETO[o.tipo.value]} {o.nome}",
                       "conta": _codigo(estado, conta), "objeto": o.externo_id} for o in achados]  # fmt: skip
            return _pergunta(estado, f"Achei mais de um parecido com \"{pedido.objeto}\". Qual?",
                             opcoes[:8])  # fmt: skip
        o = achados[0]
        objeto = {"externo_id": o.externo_id, "nome": o.nome, "tipo": o.tipo.value}
    return {"conta": conta, "objeto": objeto}


async def _buscar_objetos(
    estado: EstadoComando, conta: ContaAnuncio, citado: str, tipo: TipoPedido
) -> list[ObjetoAnuncio]:
    """Igual ao nome primeiro; senão, os que contêm o trecho (ativos antes de pausados)."""
    filtro = (ObjetoAnuncio.organizacao_id == conta.organizacao_id) & (
        ObjetoAnuncio.conta_id == conta.id
    )
    objetos = list(await estado["session"].scalars(select(ObjetoAnuncio).where(filtro)))
    if tipo == TipoPedido.VENDA:
        objetos = [o for o in objetos if o.tipo.value == "campanha"]
    alvo = normalizar(citado)
    iguais = [o for o in objetos if normalizar(o.nome) == alvo or o.externo_id == citado.strip()]
    if iguais:
        return iguais
    contem = [o for o in objetos if alvo in normalizar(o.nome)]
    if not contem:
        palavras = alvo.split()
        contem = [o for o in objetos if palavras and all(p in normalizar(o.nome) for p in palavras)]
    ordem = {"active": 0, "paused": 1}
    return sorted(contem, key=lambda o: (ordem.get(o.status.lower(), 2), o.nome))


def escolher_opcao(texto: str, opcoes: list[dict]) -> dict | None:
    """Resposta a uma pergunta pendente: id de botão ('opcao:1'), número ou o próprio nome."""
    t = texto.strip()
    if t.startswith("opcao:") and t[6:].isdigit() and int(t[6:]) < len(opcoes):
        return opcoes[int(t[6:])]
    if t.isdigit() and 1 <= int(t) <= len(opcoes):
        return opcoes[int(t) - 1]
    alvo = normalizar(t)
    iguais = [o for o in opcoes if normalizar(o["rotulo"]) == alvo]
    return iguais[0] if len(iguais) == 1 else None
