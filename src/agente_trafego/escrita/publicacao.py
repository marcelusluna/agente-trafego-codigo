"""Post do Instagram como anúncio (publicação existente).

O gestor manda o link de um Reels ou post (instagram.com/reel/..., /p/...). O anúncio
usa o próprio post: curtidas e comentários continuam somando nele, e o texto é a legenda
do post. A página, o perfil do Instagram e o botão vêm do anúncio de referência do
conjunto, como no criativo enviado por arquivo (escrita/criativo.py e escrita/lote.py).

O post precisa ser do perfil do Instagram que a conta já usa nos anúncios. Ler os posts
exige a permissão `instagram_basic`; sem ela a IA pede para reconectar o Facebook.
"""

import re
from typing import Any

from agente_trafego.integracoes.meta.cliente import ErroMeta

_LINK = re.compile(
    r"(?:https?://)?(?:www\.)?instagram\.com/(?:[A-Za-z0-9_.]+/)?(?:reels?|p|tv)/"
    r"([A-Za-z0-9_-]{5,})[^\s]*",
    re.IGNORECASE,
)
_PEDIDO = re.compile(
    r"\b(sob[ea]|subir|cri[ae]|criar|anunci[ae]|anunciar|impulsion\w*|coloc[ae]|colocar|"
    r"bot[ae]|botar|us[ae]|usar|public[ae]|publicar|vira|virar|joga|jogar|roda|rodar)\b",
    re.IGNORECASE,
)

SEM_PERMISSAO = ("Para subir post do Instagram eu preciso de uma permissão a mais no seu "
                 "Facebook. Me manda \"reconectar\", toca no botão e libera o Instagram.")  # fmt: skip


class PostIndisponivel(Exception):
    """O post não pode virar anúncio; a mensagem já está escrita para o gestor. `textos`
    traz até 3 mensagens quando há um próximo passo (o texto para o cliente)."""

    def __init__(self, mensagem: str, textos: list[str] | None = None):
        super().__init__(mensagem)
        self.textos = textos or [mensagem]


def sem_acesso(perfil: str | None, conta: str) -> PostIndisponivel:
    """O perfil do Instagram não está liberado para o gestor anunciar nessa conta."""
    arroba = f"@{perfil}" if perfil else "do Instagram do cliente"
    return PostIndisponivel(
        "sem acesso ao perfil",
        [
            (
                f"Esse post ainda não dá para subir: o perfil {arroba} não está liberado para "
                f"você anunciar na conta {conta}. Sem isso a Meta não deixa criar o anúncio."
            ),
            (
                "Próximo passo: fale com quem administra a BM do cliente para conectar o "
                "Instagram. Pode encaminhar o texto abaixo. Quando liberar, me manda o link de "
                "novo que eu subo."
            ),
            (
                "Oi! Para subirmos os anúncios usando os posts do Instagram, preciso de um "
                "acesso. Entre em business.facebook.com/settings, vá em Perfis do Instagram e "
                f'clique em {arroba}. Se aparecer "Login necessário", clique em Entrar com o '
                "login do Instagram. Depois, em Atribuir pessoas, me dê acesso com a permissão "
                f"de Anúncios, e em Ativos conectados confira se a conta de anúncio {conta} está "
                "lá. Obrigado!"
            ),
        ],
    )


async def conferir(meta, conta_ext: str, conta_nome: str, spec: dict[str, Any],
                   post: dict[str, Any]) -> None:  # fmt: skip
    """Pede para a Meta validar o criativo sem criar nada, antes de mostrar a proposta.
    Só barra a falta de acesso ao perfil; outras recusas aparecem na criação, com o
    motivo da Meta."""
    try:
        await meta.criar_criativo(conta_ext, "validação", None,
                                  campos=campos_do_criativo(spec, post), validar=True)  # fmt: skip
    except ErroMeta as e:
        if e.codigo == 200:
            raise sem_acesso(await meta.nome_do_perfil(post["ig"]), conta_nome) from None


def links(texto: str | None) -> list[dict[str, str]]:
    """Posts citados na mensagem, sem repetir, na ordem."""
    vistos, saida = set(), []
    for m in _LINK.finditer(texto or ""):
        codigo = m.group(1)
        if codigo not in vistos:
            vistos.add(codigo)
            saida.append({"tipo": "post", "shortcode": codigo, "url": m.group(0)})
    return saida


def sem_links(texto: str | None) -> str:
    return re.sub(r"\s+", " ", _LINK.sub(" ", texto or "")).strip()


def pede_para_subir(texto: str | None) -> bool:
    """Só os links, ou links com um pedido de subir. "Olha esse reels do concorrente, o
    que acha?" segue para a conversa normal."""
    resto = sem_links(texto)
    return bool(links(texto)) and (len(resto) < 3 or bool(_PEDIDO.search(resto)))


def perfil(spec: dict[str, Any]) -> str | None:
    return spec.get("instagram_user_id") or spec.get("instagram_actor_id")


async def localizar(meta, spec: dict[str, Any], shortcode: str) -> dict[str, Any]:
    """{"id", "ig"} do post no perfil que a conta usa nos anúncios."""
    ig = perfil(spec)
    if not ig:
        raise PostIndisponivel("Os anúncios desse conjunto não usam um perfil do Instagram, "
                               "então não consigo subir o post por aqui. Me manda o vídeo ou a "
                               "foto como arquivo que eu subo.")  # fmt: skip
    try:
        post = await meta.post_do_instagram(ig, shortcode)
    except ErroMeta as e:
        if e.codigo in (10, 200, 294) or (e.codigo == 100 and e.subcodigo == 33):
            raise PostIndisponivel(SEM_PERMISSAO) from None
        raise
    if post is None:
        raise PostIndisponivel("Não achei esse post no perfil do Instagram que a conta usa "
                               "nos anúncios. Se ele é de outro perfil (um criador, por "
                               "exemplo), vira anúncio de parceria, que eu ainda não faço. Se "
                               "é do cliente, confere se o link é do perfil certo.")  # fmt: skip
    if post.get("elegivel") is False:
        motivo = f" (a Meta diz: {post['motivo']})" if post.get("motivo") else ""
        raise PostIndisponivel("A Meta não deixa esse post virar anúncio" + motivo + ". Isso "
                               "costuma ser música protegida ou filtro interativo. Me manda "
                               "o vídeo como arquivo que eu subo.")  # fmt: skip
    return {"id": post["id"], "ig": ig}


SEM_ACESSO_AO_PERFIL = (  # quando só a criação (não a validação) descobre
    "A Meta não deixou usar o perfil do Instagram do cliente nessa conta de anúncio. Os "
    "anúncios que já rodam foram criados por alguém com esse acesso, mas o seu Facebook não "
    "tem. Na BM do cliente, em Contas do Instagram, abra o perfil e: em Ativos conectados, "
    "adicione essa conta de anúncio; em Parceiros (ou Pessoas), dê a você ou à sua agência "
    "acesso ao perfil com permissão de anúncios. Depois é só me mandar o link de novo."
)


def spec_de_post(criativo: dict[str, Any]) -> dict[str, Any] | None:
    """Referência que já é um post do Instagram (sem object_story_spec): página, perfil e
    botão, no formato que `localizar` e `campos_do_criativo` leem. A página vem do
    object_id ou do começo do effective_object_story_id ("<página>_<post>")."""
    ig = criativo.get("instagram_user_id") or criativo.get("instagram_actor_id")
    pagina = (
        criativo.get("object_id") or (criativo.get("effective_object_story_id") or "").split("_")[0]
    )
    if not ig or not pagina or not criativo.get("source_instagram_media_id"):
        return None
    return {"page_id": pagina, "instagram_user_id": ig, "publicacao": True,
            "cta_tipo": criativo.get("call_to_action_type")}  # fmt: skip


def campos_do_criativo(spec: dict[str, Any], post: dict[str, Any]) -> dict[str, Any]:
    """Criativo de publicação existente: página, perfil, o post e o botão da referência."""
    if spec.get("publicacao"):  # referência também é post: sem link para copiar, sem botão
        return {"object_id": spec["page_id"], "instagram_user_id": post["ig"],
                "source_instagram_media_id": post["id"]}  # fmt: skip
    origem = spec.get("link_data") or spec.get("video_data") or {}
    cta = dict(origem.get("call_to_action") or {})
    valor = dict(cta.get("value") or {})
    link = origem.get("link")
    if link and "link" not in valor and cta.get("type") not in (None, "WHATSAPP_MESSAGE"):
        valor["link"] = link
    if valor:
        cta["value"] = valor
    campos: dict[str, Any] = {"object_id": spec["page_id"], "instagram_user_id": post["ig"],
                              "source_instagram_media_id": post["id"]}  # fmt: skip
    if cta:
        campos["call_to_action"] = cta
    return campos
