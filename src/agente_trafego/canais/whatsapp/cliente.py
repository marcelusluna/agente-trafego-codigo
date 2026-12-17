import logging
from functools import lru_cache
from typing import Protocol

import httpx

from agente_trafego.config import Settings, get_settings

LIMITE_TEXTO = 4096  # limite da Cloud API por mensagem de texto


def dividir_texto(texto: str, limite: int = LIMITE_TEXTO) -> list[str]:
    """Quebra textos longos em partes, preferindo cortar em quebra de linha ou espaço."""
    partes: list[str] = []
    while len(texto) > limite:
        corte = texto.rfind("\n", 0, limite)
        if corte <= 0:
            corte = texto.rfind(" ", 0, limite)
        if corte <= 0:
            corte = limite
        partes.append(texto[:corte].rstrip())
        texto = texto[corte:].lstrip()
    if texto:
        partes.append(texto)
    return partes


log = logging.getLogger(__name__)

LIMITE_BOTAO = 20  # caracteres do título de um botão
MAX_BOTOES = 3
LIMITE_CORPO_BOTOES = 1024


class ClienteWhatsApp(Protocol):
    async def enviar_texto(
        self, para: str, texto: str, phone_number_id: str | None = None
    ) -> list[str]: ...

    async def enviar_botoes(
        self,
        para: str,
        texto: str,
        botoes: list[tuple[str, str]],
        phone_number_id: str | None = None,
    ) -> list[str]: ...

    async def enviar_link(
        self, para: str, texto: str, rotulo: str, url: str, phone_number_id: str | None = None
    ) -> list[str]: ...

    async def enviar_modelo(
        self,
        para: str,
        nome: str,
        corpo: list[str],
        botao_url: str | None = None,
        botao_resposta: str | None = None,
        idioma: str = "pt_BR",
        phone_number_id: str | None = None,
    ) -> list[str]:
        """Mensagem modelo aprovada pela Meta: a única que pode abrir conversa fora da janela
        de 24 horas depois da última mensagem do usuário."""

    async def baixar_midia(self, midia_id: str) -> tuple[bytes, str]: ...

    async def lida_e_digitando(self, message_id: str, phone_number_id: str | None = None) -> None:
        """Marca a mensagem do gestor como lida e mostra "digitando..." enquanto a IA pensa."""


class WhatsAppCloudAPI:
    def __init__(self, settings: Settings | None = None, http: httpx.AsyncClient | None = None):
        self.settings = settings or get_settings()
        self.http = http or httpx.AsyncClient(timeout=20.0)
        # Pausa entre mensagens de uma mesma resposta, como uma pessoa digitando.
        self.intervalo = self.settings.whatsapp_intervalo_mensagens
        # Espera depois de cada mensagem do gestor, para juntar as que ele manda seguidas.
        self.agrupar = self.settings.whatsapp_agrupar_segundos
        # Fotos e vídeos chegam um por mensagem: espera mais para juntar o lote inteiro.
        self.agrupar_midia = self.settings.whatsapp_agrupar_midia_segundos

    async def lida_e_digitando(self, message_id: str, phone_number_id: str | None = None) -> None:
        url, headers = self._url(phone_number_id)
        try:
            r = await self.http.post(url, headers=headers, json={
                "messaging_product": "whatsapp", "status": "read", "message_id": message_id,
                "typing_indicator": {"type": "text"},
            })  # fmt: skip
            r.raise_for_status()
        except httpx.HTTPError:  # é só cortesia: falhar aqui não impede a resposta
            log.warning("não consegui marcar como lida (mensagem %s)", message_id)

    async def enviar_texto(
        self, para: str, texto: str, phone_number_id: str | None = None
    ) -> list[str]:
        """Envia o texto (em várias mensagens se passar do limite). Devolve os ids da Meta."""
        url, headers = self._url(phone_number_id)
        ids: list[str] = []
        for parte in dividir_texto(texto):
            ids.extend(
                await self._enviar(
                    url,
                    headers,
                    {"to": para, "type": "text", "text": {"body": parte, "preview_url": False}},
                )
            )
        return ids

    def _url(self, phone_number_id: str | None) -> tuple[str, dict]:
        s = self.settings
        pnid = phone_number_id or s.whatsapp_phone_number_id
        url = f"https://graph.facebook.com/{s.whatsapp_graph_version}/{pnid}/messages"
        return url, {"Authorization": f"Bearer {s.whatsapp_access_token.get_secret_value()}"}

    async def _enviar(self, url: str, headers: dict, corpo: dict) -> list[str]:
        r = await self.http.post(
            url,
            headers=headers,
            json={"messaging_product": "whatsapp", "recipient_type": "individual", **corpo},
        )
        r.raise_for_status()
        return [m["id"] for m in r.json().get("messages", [])]

    async def enviar_botoes(
        self,
        para: str,
        texto: str,
        botoes: list[tuple[str, str]],
        phone_number_id: str | None = None,
    ) -> list[str]:
        """Mensagem com até 3 botões de resposta. Texto longo vai antes, em texto comum."""
        url, headers = self._url(phone_number_id)
        partes = dividir_texto(texto, LIMITE_CORPO_BOTOES)
        ids: list[str] = []
        for parte in partes[:-1]:
            corpo = {"to": para, "type": "text", "text": {"body": parte}}
            ids.extend(await self._enviar(url, headers, corpo))
        interativo = {
            "type": "button",
            "body": {"text": partes[-1] if partes else "Escolha uma opção:"},
            "action": {
                "buttons": [
                    {"type": "reply", "reply": {"id": i[:256], "title": t[:LIMITE_BOTAO]}}
                    for i, t in botoes[:MAX_BOTOES]
                ]
            },
        }
        ids.extend(
            await self._enviar(
                url, headers, {"to": para, "type": "interactive", "interactive": interativo}
            )
        )
        return ids

    async def enviar_link(
        self, para: str, texto: str, rotulo: str, url: str, phone_number_id: str | None = None
    ) -> list[str]:
        """Mensagem com um botão que abre um endereço (chamada para ação)."""
        u, headers = self._url(phone_number_id)
        partes = dividir_texto(texto, LIMITE_CORPO_BOTOES)
        ids: list[str] = []
        for parte in partes[:-1]:
            ids.extend(await self._enviar(u, headers, {"to": para, "type": "text",
                                                       "text": {"body": parte}}))  # fmt: skip
        interativo = {
            "type": "cta_url",
            "body": {"text": partes[-1] if partes else rotulo},
            "action": {"name": "cta_url",
                       "parameters": {"display_text": rotulo[:LIMITE_BOTAO], "url": url}},
        }  # fmt: skip
        ids.extend(await self._enviar(u, headers, {"to": para, "type": "interactive",
                                                   "interactive": interativo}))  # fmt: skip
        return ids

    async def enviar_modelo(
        self,
        para: str,
        nome: str,
        corpo: list[str],
        botao_url: str | None = None,
        botao_resposta: str | None = None,
        idioma: str = "pt_BR",
        phone_number_id: str | None = None,
    ) -> list[str]:
        u, headers = self._url(phone_number_id)
        componentes: list[dict] = [
            {"type": "body", "parameters": [{"type": "text", "text": t} for t in corpo]}
        ]
        if botao_url is not None:  # parte variável do endereço do botão
            componentes.append({"type": "button", "sub_type": "url", "index": "0",
                                "parameters": [{"type": "text", "text": botao_url}]})  # fmt: skip
        if botao_resposta is not None:  # resposta rápida: volta como payload no webhook
            componentes.append({"type": "button", "sub_type": "quick_reply", "index": "0",
                                "parameters": [{"type": "payload", "payload": botao_resposta}]})  # fmt: skip
        modelo = {"name": nome, "language": {"code": idioma}, "components": componentes}
        return await self._enviar(u, headers, {"to": para, "type": "template",
                                               "template": modelo})  # fmt: skip

    async def baixar_midia(self, midia_id: str) -> tuple[bytes, str]:
        """Baixa uma mídia recebida (áudio). Devolve (bytes, tipo MIME)."""
        s = self.settings
        headers = {"Authorization": f"Bearer {s.whatsapp_access_token.get_secret_value()}"}
        info = await self.http.get(
            f"https://graph.facebook.com/{s.whatsapp_graph_version}/{midia_id}", headers=headers
        )
        info.raise_for_status()
        dados = info.json()
        arquivo = await self.http.get(dados["url"], headers=headers)
        arquivo.raise_for_status()
        return arquivo.content, dados.get("mime_type", "audio/ogg")


@lru_cache
def get_whatsapp() -> WhatsAppCloudAPI:
    return WhatsAppCloudAPI()
