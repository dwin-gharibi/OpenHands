"""Org audit log and the org's default LLM settings."""

import logging
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import and_, or_, select

from ..db.models import AuditEvent, OrgLlmSettings
from ..identity import clock
from ..rbac.deps import require
from ..rbac.identity import RequestIdentity
from ..rbac.permissions import OrgPermission
from .common import DEFAULT_LIMIT, PREFIX, Db, Limit, audit, decode_cursor, encode_cursor

log = logging.getLogger("edition.api")

router = APIRouter(prefix=PREFIX)

P = OrgPermission


def _event_json(e: AuditEvent) -> dict:
    return {
        "id": e.id,
        "at": e.at,
        "actor_user_id": e.actor_user_id,
        "action": e.action,
        "target_type": e.target_type,
        "target_id": e.target_id,
        "details": e.details,
        "ip": e.ip,
    }


@router.get("/orgs/{org_id}/audit")
async def list_audit(
    org_id: str,
    identity: Annotated[RequestIdentity, Depends(require(P.AUDIT_VIEW))],
    db: Db,
    action: str | None = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> dict:
    stmt = (
        select(AuditEvent)
        .where(AuditEvent.org_id == org_id)
        .order_by(AuditEvent.at.desc(), AuditEvent.id.desc())
        .limit(limit + 1)
    )
    if action:
        stmt = stmt.where(AuditEvent.action == action)
    after = decode_cursor(cursor, 2)
    if after is not None:
        try:
            at = datetime.fromisoformat(after[0])
        except ValueError:
            raise HTTPException(400, "Invalid cursor") from None
        stmt = stmt.where(
            or_(AuditEvent.at < at, and_(AuditEvent.at == at, AuditEvent.id < after[1]))
        )
    rows = list((await db.execute(stmt)).scalars())
    page = rows[:limit]
    next_cursor = encode_cursor(page[-1].at.isoformat(), page[-1].id) if len(rows) > limit else None
    return {"items": [_event_json(e) for e in page], "next_cursor": next_cursor}


def _llm_json(row: OrgLlmSettings | None) -> dict:
    return {
        "provider": row.provider if row else None,
        "model": row.model if row else None,
        "base_url": row.base_url if row else None,
        "api_key_set": bool(row and row.api_key_enc),
    }


@router.get("/orgs/{org_id}/llm-default")
async def get_llm_default(
    org_id: str, identity: Annotated[RequestIdentity, Depends(require(P.LLM_MANAGE))], db: Db
) -> dict:
    return _llm_json(await db.get(OrgLlmSettings, org_id))


class LlmDefaultBody(BaseModel):
    provider: str
    model: str
    base_url: str | None = None
    api_key: str | None = None


@router.put("/orgs/{org_id}/llm-default")
async def put_llm_default(
    org_id: str,
    body: LlmDefaultBody,
    request: Request,
    identity: Annotated[RequestIdentity, Depends(require(P.LLM_MANAGE))],
    db: Db,
) -> dict:
    gateway = request.app.state.gateway
    row = await db.get(OrgLlmSettings, org_id)
    if row is None:
        row = OrgLlmSettings(org_id=org_id)
        db.add(row)
    row.provider = body.provider.strip()
    row.model = body.model.strip()
    row.base_url = (body.base_url or "").strip() or None
    key_changed = body.api_key is not None
    if body.api_key is not None:  # omitted keeps the stored key; "" clears it
        row.api_key_enc = gateway.crypto.encrypt(body.api_key) if body.api_key else None
    row.updated_at = clock.utcnow()
    await db.flush()
    await audit(
        db,
        identity,
        org_id=org_id,
        action="llm_default.updated",
        target_type="org",
        target_id=org_id,
        details={
            "provider": row.provider,
            "model": row.model,
            "base_url": row.base_url,
            "api_key": ("cleared" if not row.api_key_enc else "set") if key_changed else "kept",
        },
    )
    result = _llm_json(row)
    # Commit before the hook so it sees the new settings.
    await db.commit()
    try:
        await gateway.on_llm_default_changed(org_id)
    except Exception:
        log.exception("on_llm_default_changed failed for org %s", org_id)
    return result
