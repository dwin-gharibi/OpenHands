"""Webhooks from the Agent Server in each workspace; on the internal listener only.

The Agent Server posts conversation info to ``.../webhooks/conversations`` and batches of events
to ``.../webhooks/events/{conversation id as hex}``, with the workspace's token in
``X-Edition-Webhook-Token``. Each records the conversation as belonging to the person and org of
that workspace's row, never to anyone the payload names. A conversation's key is (workspace,
id), so a workspace can never take over another workspace's row.

These handlers only write rows and ``touch``: a workspace start holds that workspace's lock
while it calls into the workspace, so its callbacks must never wait for the lock.
"""

import json
import uuid

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Conversation, Workspace
from ..identity import clock
from ..security.tokens import hash_token, tokens_equal
from .common import Db

router = APIRouter(prefix="/internal/workspaces/{workspace_id}/webhooks")

TOKEN_HEADER = "X-Edition-Webhook-Token"
INVALID_TOKEN = "Invalid webhook token"
TITLE_MAX = 512
# Conversation info is a few kilobytes; a workspace must not make the gateway hold more.
MAX_BODY_BYTES = 1024 * 1024
TOO_LARGE = "Request body too large"


@router.post("/conversations", status_code=204)
async def conversation_info(workspace_id: str, request: Request, db: Db) -> Response:
    ws = await _authorized(db, workspace_id, request.headers.get(TOKEN_HEADER))
    info = await _json_object(request)
    title = info.get("title") if isinstance(info.get("title"), str) else None
    await _record(db, ws, _conversation_id(info.get("id")), title=title, set_title=True)
    return await _done(request, db, ws)


@router.post("/events/{conversation_hex}", status_code=204)
async def conversation_events(
    workspace_id: str, conversation_hex: str, request: Request, db: Db
) -> Response:
    # The batch itself is never read, so its size costs the gateway nothing: the Agent Server
    # sends batches of up to 5 MiB, and a 413 would make it retry and then drop them.
    ws = await _authorized(db, workspace_id, request.headers.get(TOKEN_HEADER))
    await _record(db, ws, _conversation_id(conversation_hex), title=None, set_title=False)
    return await _done(request, db, ws)


async def _authorized(db: AsyncSession, workspace_id: str, token: str | None) -> Workspace:
    ws = await db.get(Workspace, workspace_id) if token else None
    if (
        ws is None
        or token is None
        or ws.webhook_token_hash is None
        or not tokens_equal(ws.webhook_token_hash, hash_token(token))
    ):
        raise HTTPException(401, INVALID_TOKEN)
    return ws


async def _json_object(request: Request) -> dict:
    """The body as a JSON object, read up to ``MAX_BODY_BYTES`` (413 beyond, declared or not)."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise HTTPException(413, TOO_LARGE)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(413, TOO_LARGE)
    try:
        info = json.loads(body)
    except ValueError:
        raise HTTPException(400, "Invalid JSON body") from None
    if not isinstance(info, dict):
        raise HTTPException(400, "Expected a JSON object")
    return info


def _conversation_id(value: object) -> str:
    """The canonical form (dashed, lowercase) of a conversation id given dashed or as hex."""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise HTTPException(422, "Invalid conversation id") from None


async def _record(
    db: AsyncSession, ws: Workspace, conversation_id: str, *, title: str | None, set_title: bool
) -> None:
    """Insert the conversation as the workspace's person's, or refresh it; atomic either way."""
    now = clock.utcnow()
    title = title[:TITLE_MAX] if title is not None else None
    dialect = db.get_bind().dialect.name
    insert = {"postgresql": postgresql.insert, "sqlite": sqlite.insert}[dialect]
    changes = {"updated_at": now, **({"title": title} if set_title else {})}
    statement = (
        insert(Conversation)
        .values(
            workspace_id=ws.id,
            id=conversation_id,
            user_id=ws.user_id,
            org_id=ws.org_id,
            title=title,
            updated_at=now,
            created_at=now,
        )
        .on_conflict_do_update(index_elements=["workspace_id", "id"], set_=changes)
    )
    await db.execute(statement)


async def _done(request: Request, db: AsyncSession, ws: Workspace) -> Response:
    await db.commit()  # before touch, which writes in a session of its own
    await request.app.state.gateway.workspaces.touch(ws.id)
    return Response(status_code=204)
