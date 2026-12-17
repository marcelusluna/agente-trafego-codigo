"""Extrai as mensagens recebidas do payload do webhook da WhatsApp Cloud API."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class MensagemRecebida:
    wa_message_id: str
    de: str  # wa_id do remetente, já no formato aceito como destino da resposta
    tipo: str  # text, audio, image, video, document, ...
    texto: str | None
    phone_number_id: str
    midia_id: str | None = None  # áudio, foto e vídeo: id para baixar a mídia na Cloud API
    mime: str | None = None
    nome: str | None = None  # nome do perfil do WhatsApp de quem escreveu


def extrair_mensagens(payload: dict[str, Any]) -> list[MensagemRecebida]:
    msgs: list[MensagemRecebida] = []
    if payload.get("object") != "whatsapp_business_account":
        return msgs
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            phone_number_id = (value.get("metadata") or {}).get("phone_number_id", "")
            nomes = {c.get("wa_id"): (c.get("profile") or {}).get("name")
                     for c in value.get("contacts") or []}  # fmt: skip
            # Eventos de status (enviado, entregue, lido) chegam sem "messages" e são ignorados.
            for m in value.get("messages") or []:
                tipo = m.get("type", "unknown")
                texto, midia_id, mime = None, None, None
                if tipo == "text":
                    texto = (m.get("text") or {}).get("body")
                elif tipo in ("image", "video", "document"):
                    texto = (m.get(tipo) or {}).get("caption")
                    if tipo in ("image", "video"):
                        midia_id = (m.get(tipo) or {}).get("id")
                        mime = (m.get(tipo) or {}).get("mime_type")
                elif tipo == "audio":
                    midia_id = (m.get("audio") or {}).get("id")
                elif tipo == "interactive":
                    # Toque num botão: o id do botão é o que o Grafo de Entrada entende.
                    botao = (m.get("interactive") or {}).get("button_reply") or {}
                    texto = botao.get("id")
                elif tipo == "button":
                    texto = (m.get("button") or {}).get("payload")
                msgs.append(
                    MensagemRecebida(
                        wa_message_id=m["id"],
                        de=m["from"],
                        tipo=tipo,
                        texto=texto,
                        phone_number_id=phone_number_id,
                        midia_id=midia_id,
                        mime=mime,
                        nome=nomes.get(m["from"]),
                    )
                )
    return msgs
