"""Shared helpers for the edition admin API."""

import base64
import binascii
import json
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Org
from ..db.session import get_db
from ..identity.audit import AuditLog
from ..rbac.csrf import enforce_csrf_json
from ..rbac.deps import NOT_AUTHENTICATED
from ..rbac.identity import RequestIdentity, resolve_identity

PREFIX = "/api/edition/v1"
DEFAULT_LIMIT = 50
MAX_LIMIT = 200

Db = Annotated[AsyncSession, Depends(get_db)]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]


async def identity_in_org(
    request: Request, db: AsyncSession, org_id: str | None = None
) -> RequestIdentity:
    """The caller's identity resolved in ``org_id`` (None: the session's own org, ``X-Org-Id``
    or the default), whatever the route's path parameters say. For routes that need the
    caller's current org (``/me``) or name the target org in the body. 401 without a
    credential; CSRF enforced."""
    identity = await resolve_identity(
        request, db, request.app.state.gateway.settings, org_id=org_id
    )
    if identity is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, NOT_AUTHENTICATED)
    enforce_csrf_json(request, identity)
    return identity


async def instance_identity(
    request: Request, db: AsyncSession, *, allow_bound_key: bool = False
) -> RequestIdentity:
    """The caller, authenticated but bound to no org: ``X-Org-Id`` and the session's org are
    ignored, so it works while the caller's org is suspended. Org-bound API keys get 403
    unless ``allow_bound_key``; an allowed bound key must still be usable in its org (active
    org and membership, no other ``X-Org-Id``), else the usual 403.
    401 without a credential; CSRF enforced."""
    identity = await resolve_identity(
        request, db, request.app.state.gateway.settings, select_org=False
    )
    if identity is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, NOT_AUTHENTICATED)
    enforce_csrf_json(request, identity)
    if not allow_bound_key and identity.api_key is not None and identity.api_key.org_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "API key is bound to an organization")
    return identity


async def audit(
    db: AsyncSession,
    identity: RequestIdentity,
    *,
    org_id: str | None,
    action: str,
    target_type: str | None,
    target_id: str | None,
    details: dict[str, Any] | None = None,
) -> None:
    await AuditLog.record(
        db,
        actor=identity.user,
        org_id=org_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=details,
        ip=identity.ip,
    )


def encode_cursor(*key: str) -> str:
    return base64.urlsafe_b64encode(json.dumps(list(key)).encode()).decode()


def decode_cursor(cursor: str | None, parts: int) -> list[str] | None:
    if cursor is None:
        return None
    try:
        key = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (binascii.Error, ValueError):
        key = None
    if not (isinstance(key, list) and len(key) == parts and all(isinstance(k, str) for k in key)):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid cursor")
    return key


def org_json(org: Org) -> dict[str, Any]:
    return {
        "id": org.id,
        "name": org.name,
        "slug": org.slug,
        "status": org.status,
        "settings": org.settings,
        "created_at": org.created_at,
    }
