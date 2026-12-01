"""Workspace secrets.

Each workspace has three: the session key (the Agent Server's ``X-Session-API-Key``), the LLM
key (the workspace's credential for the gateway's ``/llm``) and the webhook token (the Agent
Server's credential for the gateway's internal webhooks). All three are stored Fernet-encrypted
so the gateway can hand them to the container; the LLM key and webhook token are also stored as
SHA-256 hashes for lookups. They stay stable across restarts and change only on an explicit
reset (``issue_workspace_secrets`` again).
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Workspace
from ..security.crypto import Crypto
from ..security.tokens import hash_token, new_token, tokens_equal


def issue_workspace_secrets(crypto: Crypto, ws: Workspace) -> None:
    """Give ``ws`` a fresh session key, LLM key and webhook token (rotating any old ones)."""
    session, llm, webhook = new_token(), new_token(), new_token()
    ws.session_key_enc = crypto.encrypt(session)
    ws.llm_key_enc = crypto.encrypt(llm)
    ws.llm_key_hash = hash_token(llm)
    ws.webhook_token_enc = crypto.encrypt(webhook)
    ws.webhook_token_hash = hash_token(webhook)


def _decrypt(crypto: Crypto, value: str | None) -> str:
    if not value:
        raise ValueError("workspace secret is not issued")
    return crypto.decrypt(value)


def session_key(crypto: Crypto, ws: Workspace) -> str:
    return _decrypt(crypto, ws.session_key_enc)


def llm_key(crypto: Crypto, ws: Workspace) -> str:
    return _decrypt(crypto, ws.llm_key_enc)


def webhook_token(crypto: Crypto, ws: Workspace) -> str:
    return _decrypt(crypto, ws.webhook_token_enc)


async def workspace_for_llm_key(db: AsyncSession, raw: str) -> Workspace | None:
    """The workspace whose current LLM key is ``raw``, or None."""
    if not raw:
        return None
    digest = hash_token(raw)
    result = await db.execute(select(Workspace).where(Workspace.llm_key_hash == digest))
    ws = result.scalar_one_or_none()
    if ws is None or ws.llm_key_hash is None or not tokens_equal(ws.llm_key_hash, digest):
        return None
    return ws
