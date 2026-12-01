"""Capabilities, the caller's identity, and the session's active org."""

from importlib.metadata import version

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select

from ..db.models import Org, OrgMember
from ..identity.sessions import SessionService
from .common import PREFIX, Db, audit, identity_in_org

router = APIRouter(prefix=PREFIX)


@router.get("/capabilities")
async def capabilities(request: Request) -> dict:
    settings = request.app.state.gateway.settings
    return {
        "edition": "multi-user",
        "version": version("edition-gateway"),
        "features": {
            "teams": False,
            "sso": False,
            "budgets": False,
            "sharing": False,
            "bots": False,
        },
        "auth": {"password": settings.allow_password_login, "sso_providers": []},
    }


@router.get("/me")
async def me(request: Request, db: Db) -> dict:
    identity = await identity_in_org(request, db)
    user = identity.user
    result = await db.execute(
        select(Org, OrgMember.role)
        .join(OrgMember, OrgMember.org_id == Org.id)
        .where(
            OrgMember.user_id == user.id,
            OrgMember.status == "active",
            Org.status == "active",
        )
        .order_by(OrgMember.created_at, OrgMember.org_id)
    )
    bound = identity.api_key.org_id if identity.api_key else None
    active = None
    if identity.org is not None:
        active = {
            "id": identity.org.id,
            "name": identity.org.name,
            "role": identity.membership.role if identity.membership else None,
            "permissions": sorted(identity.permissions),
        }
    return {
        "user": {
            "id": user.id,
            "email": user.email,
            "display_name": user.display_name,
            "is_instance_admin": user.is_instance_admin,
        },
        "active_org": active,
        "orgs": [
            {"id": org.id, "name": org.name, "role": role}
            for org, role in result.all()
            if bound in (None, org.id)
        ],
    }


class ActiveOrgBody(BaseModel):
    org_id: str


@router.post("/session/active-org", status_code=204)
async def set_active_org(body: ActiveOrgBody, request: Request, db: Db) -> Response:
    # Resolved in the target org, so a person can switch away from a suspended one.
    identity = await identity_in_org(request, db, body.org_id)
    if identity.session is None:
        raise HTTPException(403, "Requires a browser session")
    if identity.membership is None:
        raise HTTPException(403, "Not a member of this organization")
    gateway = request.app.state.gateway
    await SessionService(
        db, gateway.settings.session_ttl_s, gateway.settings.session_idle_s
    ).set_active_org(identity.session, body.org_id)
    await audit(
        db,
        identity,
        org_id=body.org_id,
        action="session.active_org_changed",
        target_type="org",
        target_id=body.org_id,
    )
    return Response(status_code=204)
