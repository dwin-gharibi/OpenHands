import base64

import pytest
from pydantic import ValidationError

from edition_gateway.security.crypto import Crypto
from edition_gateway.security.passwords import hash_password, verify_password
from edition_gateway.security.tokens import (
    format_api_key,
    hash_token,
    new_token,
    parse_api_key,
    tokens_equal,
)
from edition_gateway.settings import EditionSettings


def test_password_roundtrip_and_argon2id_prefix():
    hashed = hash_password("correct horse")
    assert hashed.startswith("$argon2id$")
    assert verify_password("correct horse", hashed)
    assert not verify_password("wrong", hashed)
    assert not verify_password("x", "not-a-hash")


def test_tokens_hash_and_compare():
    token = new_token()
    assert token != new_token()
    digest = hash_token(token)
    assert len(digest) == 64 and digest == hash_token(token)
    assert tokens_equal(digest, hash_token(token))
    assert not tokens_equal(digest, hash_token("other"))


def test_api_key_roundtrip():
    raw = format_api_key("abc123", "s3cret")
    assert raw == "ohk_abc123_s3cret"
    assert parse_api_key(raw) == ("abc123", "s3cret")


@pytest.mark.parametrize("raw", ["", "ohk_", "ohk_a", "Bearer x"])
def test_parse_api_key_rejects(raw):
    assert parse_api_key(raw) is None


def test_crypto_roundtrip_and_tamper():
    crypto = Crypto(bytes(range(32)))
    token = crypto.encrypt("hello")
    assert token != "hello" and crypto.decrypt(token) == "hello"
    with pytest.raises(ValueError):
        crypto.decrypt(token[:-4] + "AAAA")
    with pytest.raises(ValueError):
        crypto.decrypt("garbage")
    with pytest.raises(ValueError):
        Crypto(bytes(range(32, 64))).decrypt(token)


def _settings(tmp_path, key):
    return EditionSettings(
        public_url="http://testserver",
        secret_key=key,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'g.db'}",
    )


def test_secret_key_must_be_base64_32_bytes(tmp_path):
    key = bytes(range(32))
    for bad in ("not base64 !!", base64.b64encode(bytes(16)).decode(), ""):
        with pytest.raises(ValidationError):
            _settings(tmp_path, bad)
    for good in (
        base64.b64encode(key).decode(),
        base64.urlsafe_b64encode(key).decode().rstrip("="),
    ):
        assert _settings(tmp_path, good).secret_key_bytes() == key


async def test_gateway_state_has_crypto(public_app):
    crypto = public_app.state.gateway.crypto
    assert crypto.decrypt(crypto.encrypt("x")) == "x"


@pytest.mark.parametrize(
    "bad", [base64.b64encode(b"short-but-real-secret").decode(), "not base64 secret !!"]
)
def test_invalid_secret_key_is_not_echoed_in_error(tmp_path, bad):
    with pytest.raises(ValidationError) as exc:
        _settings(tmp_path, bad)
    assert bad not in str(exc.value)
    assert "input_value" not in str(exc.value)
