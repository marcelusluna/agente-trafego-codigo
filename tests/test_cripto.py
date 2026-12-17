import base64
import os

import boto3
import pytest
from botocore.stub import Stubber

from agente_trafego.config import Settings
from agente_trafego.seguranca.cripto import (
    PREFIXO_KMS,
    CifradorKMS,
    CifradorLocal,
    ErroCripto,
    criar_cifrador,
)

CTX_A = {"organizacao_id": "aaaa", "plataforma": "meta"}
CTX_B = {"organizacao_id": "bbbb", "plataforma": "meta"}


@pytest.fixture
def local():
    return CifradorLocal(os.urandom(32))


async def test_local_ida_e_volta_sem_texto_puro(local):
    c = await local.cifrar("EAAB-token-secreto", CTX_A)
    assert "EAAB-token-secreto" not in c
    assert await local.decifrar(c, CTX_A) == "EAAB-token-secreto"
    assert await local.cifrar("x", CTX_A) != await local.cifrar("x", CTX_A)  # nonce aleatório


async def test_local_contexto_de_outra_organizacao_nao_abre(local):
    c = await local.cifrar("token", CTX_A)
    with pytest.raises(ErroCripto):
        await local.decifrar(c, CTX_B)


async def test_local_dado_adulterado(local):
    c = await local.cifrar("token", CTX_A)
    bruto = bytearray(base64.b64decode(c.split(":", 2)[2]))
    bruto[-1] ^= 1
    with pytest.raises(ErroCripto):
        await local.decifrar("local:v1:" + base64.b64encode(bytes(bruto)).decode(), CTX_A)


async def test_local_recusa_valor_kms(local):
    with pytest.raises(ErroCripto):
        await local.decifrar(PREFIXO_KMS + "abc", CTX_A)


def test_fabrica_regras():
    with pytest.raises(ValueError, match="KMS"):
        criar_cifrador(Settings(_env_file=None, app_env="prod", cripto_provider="local"))
    with pytest.raises(ValueError, match="CRIPTO_CHAVE_LOCAL"):
        criar_cifrador(Settings(_env_file=None, cripto_provider="local"))
    chave = base64.b64encode(os.urandom(32)).decode()
    assert isinstance(
        criar_cifrador(Settings(_env_file=None, cripto_chave_local=chave)), CifradorLocal
    )
    with pytest.raises(ValueError):
        CifradorLocal(b"curta")


def _kms_stub():
    cliente = boto3.client(
        "kms", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x"
    )
    return cliente, Stubber(cliente)


async def test_kms_envia_contexto_e_chave():
    cliente, stub = _kms_stub()
    stub.add_response(
        "encrypt",
        {"CiphertextBlob": b"blob-cifrado", "KeyId": "k"},
        {"KeyId": "alias/teste", "Plaintext": b"token", "EncryptionContext": CTX_A},
    )
    stub.add_response(
        "decrypt",
        {"Plaintext": b"token", "KeyId": "k"},
        {"KeyId": "alias/teste", "CiphertextBlob": b"blob-cifrado", "EncryptionContext": CTX_A},
    )
    kms = CifradorKMS("alias/teste", "us-east-1", cliente=cliente)
    with stub:
        c = await kms.cifrar("token", CTX_A)
        assert c == PREFIXO_KMS + base64.b64encode(b"blob-cifrado").decode()
        assert await kms.decifrar(c, CTX_A) == "token"
    stub.assert_no_pending_responses()


async def test_kms_contexto_errado_vira_erro_cripto():
    cliente, stub = _kms_stub()
    stub.add_client_error("decrypt", service_error_code="InvalidCiphertextException")
    kms = CifradorKMS("alias/teste", "us-east-1", cliente=cliente)
    with stub, pytest.raises(ErroCripto):
        await kms.decifrar(PREFIXO_KMS + base64.b64encode(b"x").decode(), CTX_B)
