"""Sign-in, sign-out and invitation acceptance (JSON and HTML-form callers)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Org, User
from ..db.session import get_db
from ..identity import clock
from ..identity.audit import AuditLog
from ..identity.invitations import InvitationError, InvitationService
from ..identity.sessions import SessionService
from ..identity.users import DuplicateEmailError, UserService
from ..rbac.csrf import enforce_csrf_form
from ..rbac.deps import optional_identity
from ..rbac.identity import (
    AUTH_COOKIE,
    RequestIdentity,
    first_active_membership,
    revoke_session_cookie,
)
from ..security.passwords import hash_password, verify_password
from ..settings import EditionSettings
from ..web.pages import (
    LOGIN_PATH,
    invite_error,
    invite_mode,
    invite_page,
    login_page,
    safe_return_to,
)

router = APIRouter(prefix="/api/edition/v1")

BAD_LOGIN = "Invalid email or password"
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 1024
_FORM_TYPES = ("application/x-www-form-urlencoded", "multipart/form-data")
# Verified when the email is unknown so that response time does not reveal which emails exist.
_DUMMY_HASH = hash_password("edition-timing-equalizer")


def auth_cookie_kwargs(settings: EditionSettings) -> dict[str, Any]:
    """The one set of ``openhands_auth`` attributes, for setting and for clearing."""
    return {
        "key": AUTH_COOKIE,
        "max_age": settings.session_ttl_s,
        "path": "/",
        "secure": str(settings.public_url).startswith("https://"),
        "httponly": True,
        "samesite": "lax",
    }


def set_auth_cookie(response: Response, settings: EditionSettings, raw: str) -> None:
    response.set_cookie(value=raw, **auth_cookie_kwargs(settings))


def clear_auth_cookie(response: Response, settings: EditionSettings) -> None:
    response.set_cookie(value="", **{**auth_cookie_kwargs(settings), "max_age": 0})


def _is_form(request: Request) -> bool:
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type == "application/json":
        return False
    return content_type in _FORM_TYPES or "text/html" in request.headers.get("accept", "")


async def _read_body(request: Request) -> dict[str, Any]:
    if _is_form(request):
        form = await request.form()
        return {k: v for k, v in form.items() if isinstance(v, str)}
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid JSON body") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected a JSON object")
    return body


def _text(body: dict[str, Any], key: str) -> str | None:
    value = body.get(key)
    return value if isinstance(value, str) else None


async def _begin_session(request: Request, db: AsyncSession, user: User, org_id: str | None) -> str:
    """Replace any presented session with a new one for ``user``; return its raw token."""
    settings = request.app.state.gateway.settings
    await revoke_session_cookie(request, db, settings)
    sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
    _, raw = await sessions.create(user, org_id, request.headers.get("user-agent"))
    user.last_login_at = clock.utcnow()
    await AuditLog.record(
        db,
        actor=user,
        org_id=org_id,
        action="auth.login",
        target_type="user",
        target_id=user.id,
        ip=request.client.host if request.client else None,
    )
    return raw


@router.post("/auth/login")
async def login(request: Request, db: Annotated[AsyncSession, Depends(get_db)]) -> Response:
    # No identity yet, so JSON callers get the same Origin check as form posts.
    enforce_csrf_form(request)
    settings: EditionSettings = request.app.state.gateway.settings
    body = await _read_body(request)
    form = _is_form(request)
    return_to = _text(body, "returnTo")
    if not settings.allow_password_login:
        raise HTTPException(403, "Password sign-in is disabled")

    email, password = _text(body, "email"), _text(body, "password")
    # Exactly one argon2 verify on every path (unknown, suspended, passwordless, wrong password)
    # so response time reveals nothing about the account.
    found = await UserService(db).get_by_email(email) if email else None
    usable = found is not None and found.status == "active" and bool(found.password_hash)
    stored = found.password_hash if usable and found is not None else None
    candidate = password if password and len(password) <= MAX_PASSWORD_LENGTH else ""
    verified = verify_password(candidate, stored or _DUMMY_HASH)
    user = found if usable and verified and password else None
    if user is None:
        # One answer for unknown email, wrong password and suspended person; never logged.
        if form and "text/html" in request.headers.get("accept", ""):
            return login_page(request, return_to, BAD_LOGIN, 401)
        return JSONResponse({"detail": BAD_LOGIN}, status_code=401)

    found = await first_active_membership(db, user.id)
    raw = await _begin_session(request, db, user, found[0].id if found else None)
    if form:
        response: Response = RedirectResponse(safe_return_to(return_to), status_code=303)
    else:
        response = JSONResponse({"user_id": user.id})
    set_auth_cookie(response, settings, raw)
    return response


@router.post("/auth/logout")
async def logout(request: Request, db: Annotated[AsyncSession, Depends(get_db)]) -> Response:
    enforce_csrf_form(request)
    settings: EditionSettings = request.app.state.gateway.settings
    revoked = await revoke_session_cookie(request, db, settings)
    for session in revoked:
        user = await db.get(User, session.user_id)
        await AuditLog.record(
            db,
            actor=user,
            org_id=session.active_org_id,
            action="auth.logout",
            target_type="session",
            target_id=session.id,
            ip=request.client.host if request.client else None,
        )
    if _is_form(request):
        response: Response = RedirectResponse(LOGIN_PATH, status_code=303)
    else:
        response = Response(status_code=204)
    clear_auth_cookie(response, settings)
    response.headers["Clear-Site-Data"] = '"cache", "storage"'
    return response


@router.post("/invitations/accept")
async def accept_invitation(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    identity: Annotated[RequestIdentity | None, Depends(optional_identity)],
) -> Response:
    enforce_csrf_form(request, identity)
    settings: EditionSettings = request.app.state.gateway.settings
    body = await _read_body(request)
    form = _is_form(request)
    token = _text(body, "token") or ""

    def refuse(status: int, message: str) -> Response:
        if form:
            return invite_error(message, status)
        return JSONResponse({"detail": message}, status_code=status)

    # A key must never become a browser session: only a signed-in session (or no credential)
    # may accept. Checked before anything is read or changed, so the invitation stays open.
    if identity is not None and identity.auth != "session":
        return refuse(403, "API keys cannot accept invitations")

    invitations = InvitationService(db)
    invitation = await invitations.get_valid(token) if token else None
    if invitation is None:
        return refuse(404, "This invitation is invalid, expired or already used.")
    org = await db.get(Org, invitation.org_id)
    mode = await invite_mode(db, invitation, identity)

    def refuse_here(status: int, message: str) -> Response:
        if form:
            return invite_page(request, token, invitation, org, mode, message, status)
        return JSONResponse({"detail": message}, status_code=status)

    users = UserService(db)
    password = _text(body, "password")
    display_name = (_text(body, "display_name") or "").strip()[:200] or None
    if mode == "sign_in":
        return refuse_here(401, f"Sign in as {invitation.email} first to accept this invitation")
    if mode in ("new", "set_password"):
        if not settings.allow_password_login:
            return refuse_here(403, "Password sign-up is disabled")
        if (
            password is None
            or len(password) < MIN_PASSWORD_LENGTH
            or len(password) > MAX_PASSWORD_LENGTH
        ):
            return refuse_here(422, f"Password must be at least {MIN_PASSWORD_LENGTH} characters")

    if mode == "new":
        try:
            user = await users.create(
                invitation.email, display_name=display_name, password=password
            )
        except DuplicateEmailError:
            return refuse_here(409, "An account with this email already exists")
    else:
        user = await users.get_by_email(invitation.email)
        assert user is not None  # invite_mode found it
        if mode == "set_password":
            assert password is not None
            await users.set_password(user, password)
            if display_name and not user.display_name:
                user.display_name = display_name
    try:
        await invitations.accept(token, user)
    except InvitationError as exc:
        await db.rollback()
        return refuse(400, str(exc))

    await AuditLog.record(
        db,
        actor=user,
        org_id=invitation.org_id,
        action="invitation.accepted",
        target_type="invitation",
        target_id=invitation.id,
        ip=request.client.host if request.client else None,
    )
    same_session = identity is not None and identity.session is not None
    if mode == "confirm" and same_session:
        sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
        await sessions.set_active_org(identity.session, invitation.org_id)  # type: ignore[union-attr]
        raw = None
    else:
        raw = await _begin_session(request, db, user, invitation.org_id)
    if form:
        response: Response = RedirectResponse("/", status_code=303)
    else:
        response = JSONResponse({"user_id": user.id, "org_id": invitation.org_id})
    if raw is not None:
        set_auth_cookie(response, settings, raw)
    return response


__all__ = ["router", "auth_cookie_kwargs"]
