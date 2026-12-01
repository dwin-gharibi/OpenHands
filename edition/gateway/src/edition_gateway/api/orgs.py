"""Orgs, members and invitations."""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import (
    ApiKey,
    Conversation,
    Invitation,
    Org,
    OrgLlmSettings,
    OrgMember,
    Session,
    User,
    Workspace,
)
from ..identity import clock
from ..identity.invitations import InvitationService
from ..identity.orgs import LastOwnerError, OrgService
from ..identity.users import normalize_email
from ..rbac.deps import current_identity, require
from ..rbac.identity import RequestIdentity
from ..rbac.permissions import OrgPermission
from .common import (
    DEFAULT_LIMIT,
    PREFIX,
    Db,
    Limit,
    audit,
    decode_cursor,
    encode_cursor,
    instance_identity,
    org_json,
)

log = logging.getLogger("edition.api")

router = APIRouter(prefix=PREFIX)

P = OrgPermission
Role = Literal["owner", "admin", "member"]
MemberStatus = Literal["active", "suspended"]


async def _access_changed(request: Request, db: AsyncSession, org_id: str) -> None:
    """Commit, then stop the workspaces of anyone who lost access in the org. A hook failure is
    logged; the change stays and the request succeeds."""
    await db.commit()
    try:
        await request.app.state.gateway.on_access_changed(org_id)
    except Exception:
        log.exception("on_access_changed failed for org %s", org_id)


def _owner_guard(identity: RequestIdentity) -> None:
    if P.MEMBERS_MANAGE_OWNERS not in identity.permissions:
        raise HTTPException(403, f"Missing permission: {P.MEMBERS_MANAGE_OWNERS}")


async def _org(db: AsyncSession, org_id: str) -> Org:
    org = await OrgService(db).get(org_id)
    if org is None:
        raise HTTPException(404, "Organization not found")
    return org


# --- orgs -----------------------------------------------------------------------------------


@router.get("/orgs")
async def list_orgs(request: Request, db: Db) -> dict:
    identity = await instance_identity(request, db, allow_bound_key=True)
    query = (
        select(Org, OrgMember.role)
        .outerjoin(
            OrgMember,
            and_(OrgMember.org_id == Org.id, OrgMember.user_id == identity.user.id),
        )
        .order_by(Org.created_at, Org.slug)
    )
    bound = identity.api_key.org_id if identity.api_key else None
    if bound is not None:
        query = query.where(Org.id == bound)
    if not identity.user.is_instance_admin or bound is not None:
        query = query.where(OrgMember.status == "active")
    rows = (await db.execute(query)).all()
    return {
        "items": [
            {"id": o.id, "name": o.name, "slug": o.slug, "status": o.status, "role": role}
            for o, role in rows
        ]
    }


class OrgCreate(BaseModel):
    name: str


@router.post("/orgs", status_code=201)
async def create_org(body: OrgCreate, request: Request, db: Db) -> dict:
    identity = await instance_identity(request, db)
    if not identity.user.is_instance_admin:
        raise HTTPException(403, "Instance admin required")
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Name is required")
    org = await OrgService(db).create(name, identity.user)
    await audit(
        db,
        identity,
        org_id=org.id,
        action="org.created",
        target_type="org",
        target_id=org.id,
        details={"name": org.name},
    )
    return org_json(org)


@router.get("/orgs/{org_id}")
async def get_org(
    org_id: str, identity: Annotated[RequestIdentity, Depends(require(P.ORG_VIEW))], db: Db
) -> dict:
    return org_json(await _org(db, org_id))


class OrgSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_sharing: StrictBool | None = None
    allow_public_links: StrictBool | None = None
    allow_personal_llm_keys: StrictBool | None = None
    allow_sudo: StrictBool | None = None


class OrgPatch(BaseModel):
    name: str | None = None
    settings: OrgSettingsPatch | None = None


@router.patch("/orgs/{org_id}")
async def patch_org(
    org_id: str,
    body: OrgPatch,
    identity: Annotated[RequestIdentity, Depends(require(P.ORG_EDIT))],
    db: Db,
) -> dict:
    org = await _org(db, org_id)
    changes: dict = {}
    if body.name is not None:
        name = body.name.strip()
        if not name:
            raise HTTPException(422, "Name must not be empty")
        changes["name"] = {"from": org.name, "to": name}
        org.name = name
    if body.settings is not None:
        policy = body.settings.model_dump(exclude_none=True)
        if policy:
            changes["settings"] = policy
            await OrgService(db).update_settings(org, **policy)
    await db.flush()
    await audit(
        db,
        identity,
        org_id=org.id,
        action="org.updated",
        target_type="org",
        target_id=org.id,
        details=changes,
    )
    return org_json(org)


@router.delete("/orgs/{org_id}", status_code=204)
async def delete_org(
    org_id: str,
    request: Request,
    identity: Annotated[RequestIdentity, Depends(require(P.ORG_DELETE))],
    db: Db,
) -> Response:
    org = await _org(db, org_id)
    # Audit rows keep their org id (no foreign key) so the trail outlives the org.
    await audit(
        db,
        identity,
        org_id=org.id,
        action="org.deleted",
        target_type="org",
        target_id=org.id,
        details={"name": org.name},
    )
    workspace_ids = list(
        (await db.execute(select(Workspace.id).where(Workspace.org_id == org.id))).scalars()
    )
    await db.execute(delete(Conversation).where(Conversation.org_id == org.id))
    await db.execute(delete(Workspace).where(Workspace.org_id == org.id))
    await db.execute(delete(ApiKey).where(ApiKey.org_id == org.id))
    await db.execute(delete(Invitation).where(Invitation.org_id == org.id))
    await db.execute(delete(OrgLlmSettings).where(OrgLlmSettings.org_id == org.id))
    await db.execute(delete(OrgMember).where(OrgMember.org_id == org.id))
    await db.execute(
        update(Session).where(Session.active_org_id == org.id).values(active_org_id=None)
    )
    await db.delete(org)
    # Commit before the hook: removing the workspaces' containers and volumes must never run
    # for a deletion that did not happen, and a failure there must not undo it.
    await db.commit()
    try:
        await request.app.state.gateway.on_org_deleted(workspace_ids)
    except Exception:
        log.exception("on_org_deleted failed for org %s", org_id)
    return Response(status_code=204)


class OrgStatusBody(BaseModel):
    status: Literal["active", "suspended"]


@router.post("/admin/orgs/{org_id}/status")
async def set_org_status(org_id: str, body: OrgStatusBody, request: Request, db: Db) -> dict:
    # Deliberately not ``require``: that fails closed inside a suspended org, and this route
    # must be able to bring one back. The check is the instance-admin flag itself, and the
    # identity selects no org (headers and session org are ignored).
    identity = await instance_identity(request, db)
    if not identity.user.is_instance_admin:
        raise HTTPException(403, "Instance admin required")
    org = await _org(db, org_id)
    previous = org.status
    org.status = body.status
    await db.flush()
    await audit(
        db,
        identity,
        org_id=org.id,
        action="org.status_changed",
        target_type="org",
        target_id=org.id,
        details={"from": previous, "to": body.status},
    )
    await _access_changed(request, db, org_id)
    return org_json(org)


# --- members --------------------------------------------------------------------------------


def _member_json(member: OrgMember, user: User) -> dict:
    return {
        "user_id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "role": member.role,
        "status": member.status,
        "managed_by_sso": member.managed_by_sso,
    }


@router.get("/orgs/{org_id}/members")
async def list_members(
    org_id: str,
    identity: Annotated[RequestIdentity, Depends(require(P.MEMBERS_VIEW))],
    db: Db,
    query: str | None = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> dict:
    stmt = (
        select(OrgMember, User)
        .join(User, User.id == OrgMember.user_id)
        .where(OrgMember.org_id == org_id)
        .order_by(User.email, User.id)
        .limit(limit + 1)
    )
    if query:
        needle = f"%{query.strip().lower()}%"
        stmt = stmt.where(
            or_(
                User.email.ilike(needle),
                User.display_name.ilike(needle),
            )
        )
    after = decode_cursor(cursor, 2)
    if after is not None:
        email, uid = after
        stmt = stmt.where(or_(User.email > email, and_(User.email == email, User.id > uid)))
    rows = (await db.execute(stmt)).all()
    page = rows[:limit]
    next_cursor = encode_cursor(page[-1][1].email, page[-1][1].id) if len(rows) > limit else None
    return {"items": [_member_json(m, u) for m, u in page], "next_cursor": next_cursor}


class MemberPatch(BaseModel):
    role: Role | None = None
    status: MemberStatus | None = None


async def _target(db: AsyncSession, org: Org, uid: str) -> tuple[OrgMember, User]:
    member = await OrgService(db).membership(org.id, uid)
    user = await db.get(User, uid)
    if member is None or user is None:
        raise HTTPException(404, "Member not found")
    return member, user


@router.patch("/orgs/{org_id}/members/{uid}")
async def patch_member(
    org_id: str,
    uid: str,
    body: MemberPatch,
    request: Request,
    identity: Annotated[RequestIdentity, Depends(require(P.MEMBERS_MANAGE))],
    db: Db,
) -> dict:
    org = await _org(db, org_id)
    member, user = await _target(db, org, uid)
    role_change = body.role is not None and body.role != member.role
    status_change = body.status is not None and body.status != member.status
    touches_owner = member.role == "owner" or body.role == "owner"
    if touches_owner and (role_change or status_change):
        _owner_guard(identity)
    orgs = OrgService(db)
    old_role, old_status = member.role, member.status
    try:
        if role_change:
            await orgs.set_role(org, user, body.role)
        if status_change:
            await orgs.set_member_status(org, user, body.status)
    except LastOwnerError:
        raise HTTPException(409, "An organization must keep at least one active owner") from None
    if role_change:
        await audit(
            db,
            identity,
            org_id=org.id,
            action="member.role_changed",
            target_type="user",
            target_id=uid,
            details={"from": old_role, "to": member.role},
        )
    if status_change:
        await audit(
            db,
            identity,
            org_id=org.id,
            action="member.status_changed",
            target_type="user",
            target_id=uid,
            details={"from": old_status, "to": member.status},
        )
        await _access_changed(request, db, org_id)
    return _member_json(member, user)


@router.delete("/orgs/{org_id}/members/{uid}", status_code=204)
async def remove_member(
    org_id: str,
    uid: str,
    request: Request,
    identity: Annotated[RequestIdentity, Depends(current_identity)],
    db: Db,
) -> Response:
    if uid != identity.user.id and P.MEMBERS_MANAGE not in identity.permissions:
        raise HTTPException(403, f"Missing permission: {P.MEMBERS_MANAGE}")
    org = await _org(db, org_id)
    member, user = await _target(db, org, uid)
    if member.role == "owner":
        _owner_guard(identity)
    try:
        await OrgService(db).remove_member(org, user)
    except LastOwnerError:
        raise HTTPException(409, "An organization must keep at least one active owner") from None
    # The person's keys bound to this org are useless now; revoke them.
    await db.execute(
        update(ApiKey)
        .where(ApiKey.user_id == uid, ApiKey.org_id == org.id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=clock.utcnow())
    )
    await audit(
        db,
        identity,
        org_id=org.id,
        action="member.removed",
        target_type="user",
        target_id=uid,
        details={"role": member.role, "self": uid == identity.user.id},
    )
    await _access_changed(request, db, org_id)
    return Response(status_code=204)


# --- invitations ----------------------------------------------------------------------------


def _invitation_json(inv: Invitation) -> dict:
    return {
        "id": inv.id,
        "email": inv.email,
        "role": inv.role,
        "invited_by": inv.invited_by,
        "created_at": inv.created_at,
        "expires_at": inv.expires_at,
    }


@router.get("/orgs/{org_id}/invitations")
async def list_invitations(
    org_id: str, identity: Annotated[RequestIdentity, Depends(require(P.MEMBERS_MANAGE))], db: Db
) -> dict:
    invitations = await InvitationService(db).list_open(org_id)
    return {"items": [_invitation_json(i) for i in invitations]}


class InvitationCreate(BaseModel):
    email: str
    role: Role = "member"


@router.post("/orgs/{org_id}/invitations", status_code=201)
async def create_invitation(
    org_id: str,
    body: InvitationCreate,
    request: Request,
    identity: Annotated[RequestIdentity, Depends(require(P.MEMBERS_MANAGE))],
    db: Db,
) -> dict:
    if body.role == "owner":
        _owner_guard(identity)
    email = normalize_email(body.email)
    if "@" not in email or len(email) > 320 or " " in email:
        raise HTTPException(422, "Invalid email")
    org = await _org(db, org_id)
    existing = (
        await db.execute(
            select(OrgMember)
            .join(User, User.id == OrgMember.user_id)
            .where(OrgMember.org_id == org.id, User.email == email, OrgMember.status == "active")
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(409, "Already a member")
    service = InvitationService(db)
    for open_invitation in await service.list_open(org.id):
        if open_invitation.email == email:
            if open_invitation.role == "owner":
                _owner_guard(identity)
            await service.revoke(open_invitation)
            await audit(
                db,
                identity,
                org_id=org.id,
                action="invitation.revoked",
                target_type="invitation",
                target_id=open_invitation.id,
                details={"email": email, "reason": "replaced"},
            )
    inv, raw = await service.create(org, email, body.role, identity.user)
    await audit(
        db,
        identity,
        org_id=org.id,
        action="invitation.created",
        target_type="invitation",
        target_id=inv.id,
        details={"email": email, "role": body.role},
    )
    base = str(request.app.state.gateway.settings.public_url).rstrip("/")
    return {**_invitation_json(inv), "invite_url": f"{base}/invite/{raw}"}


@router.delete("/orgs/{org_id}/invitations/{inv_id}", status_code=204)
async def revoke_invitation(
    org_id: str,
    inv_id: str,
    identity: Annotated[RequestIdentity, Depends(require(P.MEMBERS_MANAGE))],
    db: Db,
) -> Response:
    inv = await db.get(Invitation, inv_id)
    if inv is None or inv.org_id != org_id:
        raise HTTPException(404, "Invitation not found")
    if inv.role == "owner":
        _owner_guard(identity)
    if inv.revoked_at is None and inv.accepted_at is None:
        await InvitationService(db).revoke(inv)
        await audit(
            db,
            identity,
            org_id=org_id,
            action="invitation.revoked",
            target_type="invitation",
            target_id=inv.id,
            details={"email": inv.email},
        )
    return Response(status_code=204)
