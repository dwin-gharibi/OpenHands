"""Personal API keys (the secret is shown once, at creation)."""

from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select

from ..db.models import ApiKey, Org, OrgMember
from ..identity.api_keys import ApiKeyService
from .common import PREFIX, Db, audit, instance_identity


async def _session_identity(request: Request, db: Db):
    identity = await instance_identity(request, db, allow_bound_key=True)
    if identity.auth != "session":
        raise HTTPException(403, "API keys cannot manage API keys")
    return identity


router = APIRouter(prefix=PREFIX)


def _key_json(key: ApiKey) -> dict:
    return {
        "id": key.id,
        "name": key.name,
        "org_id": key.org_id,
        "created_at": key.created_at,
        "expires_at": key.expires_at,
        "last_used_at": key.last_used_at,
    }


@router.get("/api-keys")
async def list_api_keys(request: Request, db: Db) -> dict:
    identity = await _session_identity(request, db)
    keys = await ApiKeyService(db).list_for_user(identity.user)
    return {"items": [_key_json(k) for k in keys if k.revoked_at is None]}


class ApiKeyCreate(BaseModel):
    name: str
    org_id: str | None = None
    expires_at: datetime | None = None


@router.post("/api-keys", status_code=201)
async def create_api_key(body: ApiKeyCreate, request: Request, db: Db) -> dict:
    identity = await _session_identity(request, db)
    user = identity.user
    name = body.name.strip()
    if not name or len(name) > 255:
        raise HTTPException(422, "Name must be 1-255 characters")
    if body.org_id is not None and not user.is_instance_admin:
        member = await db.get(OrgMember, (body.org_id, user.id))
        org = await db.get(Org, body.org_id)
        if member is None or member.status != "active" or org is None:
            raise HTTPException(403, "Not a member of this organization")
    elif body.org_id is not None and await db.get(Org, body.org_id) is None:
        raise HTTPException(403, "Not a member of this organization")
    key, raw = await ApiKeyService(db).create(
        user, name, org_id=body.org_id, expires_at=body.expires_at
    )
    await audit(
        db,
        identity,
        org_id=key.org_id,
        action="api_key.created",
        target_type="api_key",
        target_id=key.id,
        details={"name": name},
    )
    return {**_key_json(key), "key": raw}


@router.delete("/api-keys/{key_id}", status_code=204)
async def revoke_api_key(key_id: str, request: Request, db: Db) -> Response:
    identity = await _session_identity(request, db)
    result = await db.execute(
        select(ApiKey).where(ApiKey.id == key_id, ApiKey.user_id == identity.user.id)
    )
    key = result.scalar_one_or_none()
    if key is None:
        raise HTTPException(404, "API key not found")
    if key.revoked_at is None:
        await ApiKeyService(db).revoke(key)
        await audit(
            db,
            identity,
            org_id=key.org_id,
            action="api_key.revoked",
            target_type="api_key",
            target_id=key.id,
            details={"name": key.name},
        )
    return Response(status_code=204)
