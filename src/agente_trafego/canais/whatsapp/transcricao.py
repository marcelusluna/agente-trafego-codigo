"""Transcrição dos áudios do WhatsApp (ARQUITETURA.md, seção 5.3).

O áudio vai para o S3 antes de qualquer processamento e o Amazon Transcribe devolve o
texto em português, que segue o mesmo caminho de uma mensagem escrita. Sem provedor
configurado (`TRANSCRICAO_PROVIDER=nenhum`, o padrão até a conta da AWS existir), o gestor
recebe o pedido para mandar por texto.
"""

import asyncio
import json
import logging
import uuid
from functools import lru_cache
from typing import Any, Protocol

from agente_trafego.config import Settings, get_settings

log = logging.getLogger(__name__)

FORMATOS = {"audio/ogg": "ogg", "audio/mpeg": "mp3", "audio/mp4": "mp4", "audio/amr": "amr",
            "audio/wav": "wav", "audio/webm": "webm"}  # fmt: skip
ESPERA_MAXIMA = 120  # segundos
INTERVALO = 2.0
# Nota de voz do WhatsApp (opus) gasta uns 200 KB por minuto: 3 MB passa de 10 minutos.
TAMANHO_MAXIMO = 3 * 1024 * 1024


class AudioLongo(Exception):
    """Áudio grande demais para transcrever de uma vez."""


class Transcritor(Protocol):
    disponivel: bool

    async def transcrever(self, audio: bytes, mime: str) -> str | None: ...


class SemTranscricao:
    disponivel = False

    async def transcrever(self, audio: bytes, mime: str) -> str | None:
        return None


class TranscribeAWS:
    """Amazon Transcribe em lote: sobe o áudio, cria o job e espera o resultado."""

    disponivel = True

    def __init__(self, settings: Settings, s3: Any = None, transcribe: Any = None):
        self.bucket = settings.transcricao_bucket
        if s3 is None or transcribe is None:
            import boto3

            sessao = boto3.Session(
                profile_name=settings.aws_profile or None, region_name=settings.aws_region
            )
            s3 = s3 or sessao.client("s3")
            transcribe = transcribe or sessao.client("transcribe")
        self.s3, self.transcribe = s3, transcribe

    async def transcrever(self, audio: bytes, mime: str) -> str | None:
        if len(audio) > TAMANHO_MAXIMO:
            raise AudioLongo
        formato = FORMATOS.get(mime.split(";")[0].strip(), "ogg")
        nome = f"agente-{uuid.uuid4().hex}"
        chave = f"audios/whatsapp/{nome}.{formato}"
        saida = f"transcricoes/{nome}.json"
        try:
            return await self._transcrever(audio, formato, nome, chave, saida)
        finally:
            # Áudio e texto saem da AWS assim que o texto é lido (política de privacidade);
            # o bucket ainda apaga tudo em 1 dia caso esta limpeza falhe.
            await self._apagar(nome, chave, saida)

    async def _apagar(self, nome: str, chave: str, saida: str) -> None:
        for k in (chave, saida):
            try:
                await asyncio.to_thread(self.s3.delete_object, Bucket=self.bucket, Key=k)
            except Exception:  # noqa: BLE001 - limpeza não pode derrubar a resposta
                log.warning("não apagou %s do bucket de áudios", k)
        try:
            await asyncio.to_thread(
                self.transcribe.delete_transcription_job, TranscriptionJobName=nome
            )
        except Exception:  # noqa: BLE001 - o job pode nem ter sido criado
            log.info("job de transcrição %s não apagado (pode não ter sido criado)", nome)

    async def _transcrever(
        self, audio: bytes, formato: str, nome: str, chave: str, saida: str
    ) -> str | None:
        await asyncio.to_thread(self.s3.put_object, Bucket=self.bucket, Key=chave, Body=audio)
        await asyncio.to_thread(
            self.transcribe.start_transcription_job,
            TranscriptionJobName=nome,
            LanguageCode="pt-BR",
            MediaFormat=formato,
            Media={"MediaFileUri": f"s3://{self.bucket}/{chave}"},
            OutputBucketName=self.bucket,
            OutputKey=saida,
        )
        espera = 0.0
        while espera < ESPERA_MAXIMA:
            job = await asyncio.to_thread(
                self.transcribe.get_transcription_job, TranscriptionJobName=nome
            )
            status = job["TranscriptionJob"]["TranscriptionJobStatus"]
            if status == "COMPLETED":
                obj = await asyncio.to_thread(self.s3.get_object, Bucket=self.bucket, Key=saida)
                corpo = json.loads(obj["Body"].read())
                textos = corpo.get("results", {}).get("transcripts", [])
                return " ".join(t.get("transcript", "") for t in textos).strip() or None
            if status == "FAILED":
                log.warning("transcrição falhou: %s", job["TranscriptionJob"].get("FailureReason"))
                return None
            await asyncio.sleep(INTERVALO)
            espera += INTERVALO
        log.warning("transcrição passou de %ss", ESPERA_MAXIMA)
        return None


@lru_cache
def get_transcritor() -> Transcritor:
    s = get_settings()
    if s.transcricao_provider == "aws" and s.transcricao_bucket:
        return TranscribeAWS(s)
    return SemTranscricao()
