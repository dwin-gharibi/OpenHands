import hashlib
import hmac
import secrets

API_KEY_PREFIX = "ohk_"


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def tokens_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def format_api_key(key_id: str, secret: str) -> str:
    return f"{API_KEY_PREFIX}{key_id}_{secret}"


def parse_api_key(raw: str) -> tuple[str, str] | None:
    """Split ``ohk_<key_id>_<secret>``; key_id must not contain ``_``."""
    if not raw.startswith(API_KEY_PREFIX):
        return None
    key_id, sep, secret = raw[len(API_KEY_PREFIX) :].partition("_")
    if not sep or not key_id or not secret:
        return None
    return key_id, secret
