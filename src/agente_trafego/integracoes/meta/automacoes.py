"""Recursos automáticos de criativo da Meta (Advantage+ criativo).

Na API v27 vários vêm ligados por padrão quando ninguém diz nada: retoque de imagem,
música gerada, variações de texto, comentários em destaque, produtos do catálogo no
anúncio, anúncio de vários anunciantes. Eles mudam o que o público vê sem o gestor
escolher e bagunçam a leitura do teste de criativo. Todo criativo que a IA cria sai
com todos desligados; quem quiser ligar faz no Gerenciador.
"""

from typing import Any

DESLIGAR = (
    "adapt_to_placement", "add_text_overlay", "description_automation", "generate_cta",
    "image_animation", "image_background_gen", "image_templates", "image_touchups",
    "inline_comment", "media_type_automation", "multi_photo_to_video", "music_generation",
    "product_extensions", "profile_card", "replace_media_text", "reveal_details_over_time",
    "show_destination_blurbs", "show_summary", "site_extensions",
    "text_extraction_for_headline", "text_extraction_for_tap_target", "text_optimizations",
    "text_overlay_translation", "text_translation", "translate_voiceover",
    "video_highlights", "video_to_image",
)  # fmt: skip

NOMES = {
    "adapt_to_placement": "retoques de imagem", "image_touchups": "retoques de imagem",
    "image_templates": "sobreposições na imagem", "add_text_overlay": "sobreposições na imagem",
    "image_animation": "animação de imagem", "image_background_gen": "fundo gerado por IA",
    "music_generation": "música automática", "text_optimizations": "variações de texto",
    "description_automation": "descrição automática", "generate_cta": "botão gerado",
    "inline_comment": "comentários em destaque", "product_extensions": "produtos do catálogo",
    "site_extensions": "links do site", "video_highlights": "destaques do vídeo",
    "video_to_image": "imagem tirada do vídeo", "multi_photo_to_video": "vídeo de fotos",
    "text_translation": "tradução de texto", "translate_voiceover": "tradução de voz",
    "contextual_multi_ads": "anúncios de vários anunciantes",
}  # fmt: skip


def parametros(recusados: set[str] = frozenset()) -> dict[str, Any]:
    """O que vai junto do POST de criativo para desligar tudo."""
    features: dict[str, Any] = {}
    for f in DESLIGAR:
        if f in recusados:
            continue
        item: dict[str, Any] = {"enroll_status": "OPT_OUT"}
        if f == "product_extensions":
            item["action_metadata"] = {"type": "MANUAL"}
        features[f] = item
    params: dict[str, Any] = {"degrees_of_freedom_spec": {"creative_features_spec": features}}
    if "contextual_multi_ads" not in recusados:
        params["contextual_multi_ads"] = {"enroll_status": "OPT_OUT"}
    return params


def citados_no_erro(mensagem: str, ja: set[str]) -> set[str]:
    """Recursos que a Meta recusou por nome (não elegíveis nesta conta ou formato)."""
    texto = mensagem.lower()
    return {f for f in (*DESLIGAR, "contextual_multi_ads") if f in texto and f not in ja}


def ligadas(criativo: dict[str, Any]) -> list[str]:
    """Nomes legíveis dos recursos automáticos ligados num criativo lido da Meta."""
    spec = ((criativo.get("degrees_of_freedom_spec") or {}).get("creative_features_spec")
            or {})  # fmt: skip
    nomes = []
    for f, det in spec.items():
        if isinstance(det, dict) and det.get("enroll_status") == "OPT_IN":
            nomes.append(NOMES.get(f, f.replace("_", " ")))
    multi = criativo.get("contextual_multi_ads") or {}
    if isinstance(multi, dict) and multi.get("enroll_status") == "OPT_IN":
        nomes.append(NOMES["contextual_multi_ads"])
    return sorted(set(nomes))
