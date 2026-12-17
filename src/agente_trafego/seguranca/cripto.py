"""Criptografia dos tokens das plataformas.

O token nunca vai em texto puro para o banco. Cada valor cifrado carrega um
contexto (organizacao_id e plataforma) que precisa ser o mesmo na hora de decifrar:
um token copiado para a linha de outra organização simplesmente não abre.
"""

import asyncio
import base64
import json
import os
from functools import lru_cache
from typing import Protocol

import boto3
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from agente_trafego.config import Settings, get_settings

PREFIXO_LOCAL = "local:v1:"
PREFIXO_KMS = "kms:v1:"


class ErroCripto(Exception):
    """Não foi possível cifrar ou decifrar (chave errada, contexto errado ou dado adulterado)."""


class Cifrador(Protocol):
    async def cifrar(self, texto: str, contexto: dict[str, str]) -> str: ...
    async def decifrar(self, cifrado: str, contexto: dict[str, str]) -> str: ...


def _aad(contexto: dict[str, str]) -> bytes:
    return json.dumps(contexto, sort_keys=True, separators=(",", ":")).encode()


class CifradorLocal:
    """AES-256-GCM com chave do .env. Só para desenvolvimento e testes."""

    def __init__(self, chave: bytes):
        if len(chave) != 32:
            raise ValueError("CRIPTO_CHAVE_LOCAL precisa ter 32 bytes (base64 de 32 bytes)")
        self._aes = AESGCM(chave)

    async def cifrar(self, texto: str, contexto: dict[str, str]) -> str:
        nonce = os.urandom(12)
        ct = self._aes.encrypt(nonce, texto.encode(), _aad(contexto))
        return PREFIXO_LOCAL + base64.b64encode(nonce + ct).decode()

    async def decifrar(self, cifrado: str, contexto: dict[str, str]) -> str:
        if not cifrado.startswith(PREFIXO_LOCAL):
            raise ErroCripto("valor não foi cifrado com a chave local")
        bruto = base64.b64decode(cifrado.removeprefix(PREFIXO_LOCAL))
        try:
            return self._aes.decrypt(bruto[:12], bruto[12:], _aad(contexto)).decode()
        except InvalidTag:
            raise ErroCripto("falha ao decifrar (contexto ou chave não conferem)") from None


class CifradorKMS:
    """AWS KMS com EncryptionContext. Tokens de plataforma cabem no limite de 4 KB do Encrypt."""

    def __init__(self, key_id: str, region: str, profile: str | None = None, cliente=None):
        if not key_id:
            raise ValueError("KMS_KEY_ID não configurado")
        self.key_id = key_id
        self._kms = cliente or boto3.Session(profile_name=profile, region_name=region).client("kms")

    async def cifrar(self, texto: str, contexto: dict[str, str]) -> str:
        r = await asyncio.to_thread(
            self._kms.encrypt,
            KeyId=self.key_id,
            Plaintext=texto.encode(),
            EncryptionContext=contexto,
        )
        return PREFIXO_KMS + base64.b64encode(r["CiphertextBlob"]).decode()

    async def decifrar(self, cifrado: str, contexto: dict[str, str]) -> str:
        if not cifrado.startswith(PREFIXO_KMS):
            raise ErroCripto("valor não foi cifrado com KMS")
        try:
            r = await asyncio.to_thread(
                self._kms.decrypt,
                KeyId=self.key_id,
                CiphertextBlob=base64.b64decode(cifrado.removeprefix(PREFIXO_KMS)),
                EncryptionContext=contexto,
            )
        except self._kms.exceptions.InvalidCiphertextException:
            raise ErroCripto("falha ao decifrar no KMS (contexto ou chave não conferem)") from None
        return r["Plaintext"].decode()


def criar_cifrador(settings: Settings) -> Cifrador:
    if settings.cripto_provider == "kms":
        return CifradorKMS(settings.kms_key_id, settings.aws_region, settings.aws_profile)
    if settings.app_env == "prod":
        raise ValueError("Em produção a criptografia precisa ser KMS (CRIPTO_PROVIDER=kms)")
    chave = settings.cripto_chave_local.get_secret_value()
    if not chave:
        raise ValueError(
            "CRIPTO_CHAVE_LOCAL vazio. Gere com: uv run python scripts/gerar_chave_local.py"
        )
    return CifradorLocal(base64.b64decode(chave))


@lru_cache
def get_cifrador() -> Cifrador:
    return criar_cifrador(get_settings())
