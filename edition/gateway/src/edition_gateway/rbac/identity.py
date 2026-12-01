"""Who is calling: a request's credential resolved to a person, an org and permissions.

Credentials, in order: the ``openhands_auth`` session cookie, then ``Authorization: Bearer
ohk_...`` (a personal API key). ``X-Session-API-Key`` is never a credential: Canvas always sends
the placeholder ``edition-session`` there. A request carrying two ``openhands_auth`` cookies has
no session: one was planted (e.g. by a sibling subdomain), and neither is trusted.

The org, first match wins:

1. an API key's bound org; a request naming any other org gets 403;
2. ``org_id``, the org a route acts on (``optional_identity`` passes the ``{org_id}`` path
   parameter);
3. the ``X-Org-Id`` header;
4. the session's ``active_org_id``, while the person can still act there;
5. the person's first active membership in an active org; else no org and no permissions.

An org named explicitly (1-3) must be one the person belongs to (instance admins: any org), and
both the org and the membership must be active; otherwise the request gets 403. The session's
active org (4) is only a preference: when the person has left it, or it or their membership is
suspended, the next rule applies, so a session never gets stuck in an org it cannot use.
"""

from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException, status
from fastapi.requests import HTTPConnection
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import cookie_parser

from ..db.models import ApiKey, Org, OrgMember, Session, User
from ..identity.api_keys import ApiKeyService
from ..identity.sessions import SessionService
from ..security.tokens import hash_token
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


class UserSuspendedError(HTTPException):
    """403 ``User is suspended``: a valid credential whose owner is suspended."""

    def __init__(self) -> None:
        super().__init__(status.HTTP_403_FORBIDDEN, USER_SUSPENDED)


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
    select_org: bool = True,
) -> RequestIdentity | None:
    """The caller's identity, or None without a valid credential.

    Raises 403 (HTTPException) for a suspended person (``UserSuspendedError``) and for an
    explicitly named org they may not use. Accepts HTTP requests and WebSocket handshakes alike.
    ``select_org=False`` skips org selection (no org, no permissions). Touches the session's
    last-seen or the key's last-used time (flushed, not committed).
    """
    session, api_key = await _authenticate(request, db, settings)
    credential = session if session is not None else api_key
    if credential is None:
        return None
    user = await db.get(User, credential.user_id)
    if user is None:
        return None
    if user.status != "active":
        raise UserSuspendedError()
    if select_org:
        org, membership = await _resolve_org(request, db, user, session, api_key, org_id)
    else:
        # Instance-level routes select no org, whatever the headers or session say. A bound
        # key still must be usable in its org (and name no other): same 403s as elsewhere.
        if api_key is not None and api_key.org_id is not None:
            await _resolve_org(request, db, user, session, api_key, None)
        org, membership = None, None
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


MAX_LOGOUT_COOKIES = 5


async def revoke_session_cookie(
    request: HTTPConnection, db: AsyncSession, settings: EditionSettings
) -> list[Session]:
    """Revoke every session the request's ``openhands_auth`` cookies name; return them.

    For sign-out. It does not resolve the caller, so it works for a suspended person, for an
    expired session, and when a planted duplicate cookie leaves the request without a session.
    Sessions are found by token hash and revoked whatever their expiry; ``last_seen_at`` is not
    touched. At most ``MAX_LOGOUT_COOKIES`` distinct values are read, the rest are ignored.
    Unknown tokens and sessions that were already revoked are skipped.
    """
    sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
    distinct = list(dict.fromkeys(raw for raw in _auth_cookie_values(request) if raw))
    revoked = []
    for raw in distinct[:MAX_LOGOUT_COOKIES]:
        result = await db.execute(select(Session).where(Session.token_hash == hash_token(raw)))
        session = result.scalar_one_or_none()
        if session is not None and session.revoked_at is None:
            await sessions.revoke(session)
            revoked.append(session)
    return revoked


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
    # Suspended people's credentials come back so resolve_identity can answer 403, not 401.
    raw_sessions = _auth_cookie_values(request)
    if len(raw_sessions) == 1 and raw_sessions[0]:
        sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
        session = await sessions.authenticate(raw_sessions[0], allow_suspended_user=True)
        if session is not None:
            return session, None
    raw_key = _bearer_token(request)
    if raw_key:
        return None, await ApiKeyService(db).authenticate(raw_key, allow_suspended_user=True)
    return None, None


def _auth_cookie_values(request: HTTPConnection) -> list[str]:
    """Every ``openhands_auth`` value the request carries, across all Cookie headers.

    ``request.cookies`` keeps only the last of several same-named cookies, so the headers are
    read pair by pair.
    """
    values = []
    for header in request.headers.getlist("cookie"):
        for pair in header.split(";"):
            parsed = cookie_parser(pair)
            if AUTH_COOKIE in parsed:
                values.append(parsed[AUTH_COOKIE])
    return values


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
        if found is not None and _suspension(*found) is None:
            return found
        # The person left that org, or it or their membership is suspended: fall back.
    return await first_active_membership(db, user.id) or (None, None)


async def _named_org(db: AsyncSession, user: User, org_id: str) -> tuple[Org, OrgMember | None]:
    found = await _org_and_membership(db, user, org_id)
    if found is None:
        raise _forbidden(NOT_A_MEMBER)
    reason = _suspension(*found)
    if reason is not None:
        raise _forbidden(reason)
    return found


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


def _suspension(org: Org, membership: OrgMember | None) -> str | None:
    """Why the person cannot act in ``org`` right now, or None if they can."""
    if org.status != "active":
        return ORG_SUSPENDED
    if membership is not None and membership.status != "active":
        return MEMBERSHIP_SUSPENDED
    return None


def _forbidden(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, detail)
