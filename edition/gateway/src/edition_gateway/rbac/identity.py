"""Who is calling: a request's credential resolved to a person, an org and permissions.

Credentials, in order: the ``openhands_auth`` session cookie, then ``Authorization: Bearer
ohk_...`` (a personal API key). ``X-Session-API-Key`` is never a credential: Canvas always sends
the placeholder ``edition-session`` there.

The org, first match wins:

1. an API key's bound org; a request naming any other org gets 403;
2. ``org_id``, the org a route acts on (``optional_identity`` passes the ``{org_id}`` path
   parameter);
3. the ``X-Org-Id`` header;
4. the session's ``active_org_id``, unless the person has since left that org;
5. the person's first active membership in an active org; else no org and no permissions.

An org named by 1-4 must be one the person belongs to (instance admins: any org), and both the
org and the membership must be active; otherwise the request gets 403.
"""

from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException, status
from fastapi.requests import HTTPConnection
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import ApiKey, Org, OrgMember, Session, User
from ..identity.api_keys import ApiKeyService
from ..identity.sessions import SessionService
from ..settings import EditionSettings
from .permissions import NO_PERMISSIONS, OrgPermission, permissions_for

AUTH_COOKIE = "openhands_auth"
ORG_HEADER = "X-Org-Id"

AuthMethod = Literal["session", "api_key"]

USER_SUSPENDED = "User is suspended"
ORG_SUSPENDED = "Organization is suspended"
MEMBERSHIP_SUSPENDED = "User membership is suspended"
NOT_A_MEMBER = "Not a member of this organization"
KEY_BOUND_ELSEWHERE = "API key is bound to a different organization"


@dataclass(frozen=True, slots=True)
class RequestIdentity:
    user: User
    org: Org | None
    membership: OrgMember | None  # None for an instance admin in an org they do not belong to
    auth: AuthMethod
    session: Session | None
    api_key: ApiKey | None
    permissions: frozenset[OrgPermission]  # in ``org``; empty when there is no org
    ip: str | None  # the direct peer address, for audit


async def resolve_identity(
    request: HTTPConnection,
    db: AsyncSession,
    settings: EditionSettings,
    *,
    org_id: str | None = None,
) -> RequestIdentity | None:
    """The caller's identity, or None without a valid credential.

    Raises 403 (HTTPException) for a suspended user, org or membership and for an org the
    caller may not use. Accepts HTTP requests and WebSocket handshakes alike. Touches the
    session's last-seen or the key's last-used time (flushed, not committed).
    """
    session, api_key = await _authenticate(request, db, settings)
    credential = session if session is not None else api_key
    if credential is None:
        return None
    user = await db.get(User, credential.user_id)
    if user is None:
        return None
    if user.status != "active":
        raise _forbidden(USER_SUSPENDED)
    org, membership = await _resolve_org(request, db, user, session, api_key, org_id)
    if org is None:
        permissions = NO_PERMISSIONS
    else:
        role = membership.role if membership else None
        permissions = permissions_for(role, instance_admin=user.is_instance_admin)
    return RequestIdentity(
        user=user,
        org=org,
        membership=membership,
        auth="session" if session is not None else "api_key",
        session=session,
        api_key=api_key,
        permissions=permissions,
        ip=request.client.host if request.client else None,
    )


async def first_active_membership(db: AsyncSession, user_id: str) -> tuple[Org, OrgMember] | None:
    """The person's earliest active membership in an active org, with that org.

    This is their default org, e.g. for a new session's ``active_org_id``.
    """
    result = await db.execute(
        select(Org, OrgMember)
        .join(OrgMember, OrgMember.org_id == Org.id)
        .where(
            OrgMember.user_id == user_id,
            OrgMember.status == "active",
            Org.status == "active",
        )
        .order_by(OrgMember.created_at, OrgMember.org_id)
        .limit(1)
    )
    row = result.first()
    return (row[0], row[1]) if row is not None else None


async def _authenticate(
    request: HTTPConnection, db: AsyncSession, settings: EditionSettings
) -> tuple[Session | None, ApiKey | None]:
    # Suspended users' credentials come back so resolve_identity can answer 403, not 401.
    raw_session = request.cookies.get(AUTH_COOKIE)
    if raw_session:
        sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
        session = await sessions.authenticate(raw_session, allow_suspended_user=True)
        if session is not None:
            return session, None
    raw_key = _bearer_token(request)
    if raw_key:
        return None, await ApiKeyService(db).authenticate(raw_key, allow_suspended_user=True)
    return None, None


def _bearer_token(request: HTTPConnection) -> str | None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        return None
    return token.strip() or None


async def _resolve_org(
    request: HTTPConnection,
    db: AsyncSession,
    user: User,
    session: Session | None,
    api_key: ApiKey | None,
    org_id: str | None,
) -> tuple[Org | None, OrgMember | None]:
    header = request.headers.get(ORG_HEADER, "").strip() or None
    if api_key is not None and api_key.org_id is not None:
        if any(named not in (None, api_key.org_id) for named in (org_id, header)):
            raise _forbidden(KEY_BOUND_ELSEWHERE)
        return await _named_org(db, user, api_key.org_id)
    named = org_id or header
    if named is not None:
        return await _named_org(db, user, named)
    if session is not None and session.active_org_id is not None:
        found = await _org_and_membership(db, user, session.active_org_id)
        if found is not None:  # else the person has left that org: fall back
            return _check_active(*found)
    return await first_active_membership(db, user.id) or (None, None)


async def _named_org(db: AsyncSession, user: User, org_id: str) -> tuple[Org, OrgMember | None]:
    found = await _org_and_membership(db, user, org_id)
    if found is None:
        raise _forbidden(NOT_A_MEMBER)
    return _check_active(*found)


async def _org_and_membership(
    db: AsyncSession, user: User, org_id: str
) -> tuple[Org, OrgMember | None] | None:
    """The org and the person's membership in it; None if it is gone or not theirs to use."""
    org = await db.get(Org, org_id)
    if org is None:
        return None
    membership = await db.get(OrgMember, (org_id, user.id))
    if membership is None and not user.is_instance_admin:
        return None
    return org, membership


def _check_active(org: Org, membership: OrgMember | None) -> tuple[Org, OrgMember | None]:
    if org.status != "active":
        raise _forbidden(ORG_SUSPENDED)
    if membership is not None and membership.status != "active":
        raise _forbidden(MEMBERSHIP_SUSPENDED)
    return org, membership


def _forbidden(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, detail)
