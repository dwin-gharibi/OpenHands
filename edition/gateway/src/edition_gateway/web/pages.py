"""HTML pages: sign-in, sign-out confirmation, invitation acceptance. Jinja2, autoescaped."""

from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Invitation, Org
from ..db.session import get_db
from ..identity.invitations import InvitationService
from ..identity.orgs import OrgService
from ..identity.users import UserService
from ..rbac.deps import optional_identity
from ..rbac.identity import RequestIdentity

LOGIN_PATH = "/login"
LOGOUT_API = "/api/edition/v1/auth/logout"

_env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=True,
    trim_blocks=True,
    lstrip_blocks=True,
)

# Inline CSS only; no scripts, no external assets; forms post to this origin.
_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'none'"
)


def safe_return_to(value: str | None) -> str:
    """``value`` if it is a relative path on this site (one leading ``/``), else ``/``."""
    if not value or not value.startswith("/") or value.startswith(("//", "/\\")):
        return "/"
    if any(ord(c) < 0x20 or c == "\x7f" or c == "\\" for c in value):
        return "/"
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return "/"
    return value


def render(template: str, status_code: int = 200, **context: object) -> HTMLResponse:
    response = HTMLResponse(_env.get_template(template).render(**context), status_code=status_code)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = _CSP
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def login_page(
    request: Request, return_to: str | None, error: str | None = None, status_code: int = 200
) -> HTMLResponse:
    settings = request.app.state.gateway.settings
    return render(
        "login.html",
        status_code,
        allow_password=settings.allow_password_login,
        return_to=safe_return_to(return_to),
        error=error,
    )


def invite_error(message: str, status_code: int) -> HTMLResponse:
    return render("invite.html", status_code, mode="error", error=message)


def invite_page(
    request: Request,
    token: str,
    invitation: Invitation,
    org: Org | None,
    mode: str,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return render(
        "invite.html",
        status_code,
        mode=mode,  # new | set_password | confirm | sign_in
        token=token,
        email=invitation.email,
        org_name=org.name if org else "",
        role=invitation.role,
        allow_password=request.app.state.gateway.settings.allow_password_login,
        login_url=f"{LOGIN_PATH}?returnTo=/invite/{token}",
        error=error,
    )


async def invite_mode(
    db: AsyncSession, invitation: Invitation, identity: RequestIdentity | None
) -> str:
    """How the accept page treats this invitation (see ``api.auth`` for the matching rules)."""
    user = await UserService(db).get_by_email(invitation.email)
    if user is None:
        return "new"
    if identity is not None and identity.user.id == user.id:
        return "confirm"
    # Only the setup invitation (created by bootstrap, no inviter) for a never-used passwordless
    # account that already belongs to the org may set a password without signing in.
    if (
        invitation.invited_by is None
        and user.password_hash is None
        and user.last_login_at is None
        and await OrgService(db).membership(invitation.org_id, user.id) is not None
    ):
        return "set_password"
    return "sign_in"


router = APIRouter()


@router.get("/login", response_class=HTMLResponse)
async def login(request: Request, returnTo: str | None = None) -> HTMLResponse:  # noqa: N803
    return login_page(request, returnTo)


@router.get("/logout", response_class=HTMLResponse)
async def logout_confirm() -> HTMLResponse:
    # A GET must never sign anyone out (a cross-site link could trigger it): confirm first.
    return render("logout.html", action=LOGOUT_API)


@router.get("/invite/{token}", response_class=HTMLResponse)
async def invite(
    request: Request,
    token: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    identity: Annotated[RequestIdentity | None, Depends(optional_identity)],
) -> HTMLResponse:
    invitation = await InvitationService(db).get_valid(token)
    if invitation is None:
        return invite_error("This invitation is invalid, expired or already used.", 404)
    org = await db.get(Org, invitation.org_id)
    # An API key is not a signed-in person here: only a browser session can confirm.
    session_identity = identity if identity is not None and identity.auth == "session" else None
    mode = await invite_mode(db, invitation, session_identity)
    return invite_page(request, token, invitation, org, mode)
