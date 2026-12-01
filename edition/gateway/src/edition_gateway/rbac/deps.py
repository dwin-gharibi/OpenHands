"""FastAPI dependencies: the caller's identity and org permission checks.

Use ``Depends(current_identity)`` on JSON API routes and ``Depends(require(OrgPermission.X))``
where a permission is needed. A route path parameter named ``org_id`` is the org the route acts
on: the identity, and so every permission check, is resolved in that org.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.session import get_db
from .csrf import enforce_csrf_json
from .identity import RequestIdentity, UserSuspendedError, resolve_identity
from .permissions import OrgPermission

NOT_AUTHENTICATED = "Not authenticated"
ORG_PATH_PARAM = "org_id"
_STATE_KEY = "edition_identity"


async def optional_identity(
    request: Request, db: Annotated[AsyncSession, Depends(get_db)]
) -> RequestIdentity | None:
    """The caller's identity, or None: for pages that also work signed out (sign-in, invites).

    A suspended person counts as signed out here (None, not 403), so those pages still render
    and can replace the cookie. Other refusals, such as an explicitly named org the caller may
    not use, still raise 403. No CSRF check: a route taking unsafe methods with it must call
    ``enforce_csrf_form`` or ``enforce_csrf_json`` itself. Sign-out should not resolve the
    caller at all; it uses ``revoke_session_cookie``.
    """
    try:
        return await _cached_identity(request, db)
    except UserSuspendedError:
        return None


async def current_identity(
    request: Request, db: Annotated[AsyncSession, Depends(get_db)]
) -> RequestIdentity:
    """The caller's identity: 401 without one, 403 for a suspended person.

    Cookie-authenticated unsafe requests must also pass ``enforce_csrf_json`` (403 otherwise),
    so JSON API routes are protected without further code.
    """
    identity = await _cached_identity(request, db)
    if identity is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, NOT_AUTHENTICATED)
    enforce_csrf_json(request, identity)
    return identity


def require(permission: OrgPermission) -> Callable[..., Awaitable[RequestIdentity]]:
    """A dependency returning the caller's identity: 403 without ``permission`` in its org."""

    async def dependency(
        identity: Annotated[RequestIdentity, Depends(current_identity)],
    ) -> RequestIdentity:
        if permission not in identity.permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Missing permission: {permission}")
        return identity

    return dependency


async def _cached_identity(request: Request, db: AsyncSession) -> RequestIdentity | None:
    """``resolve_identity`` once per request and route org, cached on ``request.state``.

    The cache is keyed by the route's ``org_id``, so an identity resolved before routing (e.g.
    in a middleware, which has no path parameters yet) is never reused for a route acting on an
    org. Refusals (403) are not cached.
    """
    org_id = request.path_params.get(ORG_PATH_PARAM)
    cached = getattr(request.state, _STATE_KEY, None)
    if cached is not None and cached[0] == org_id:
        return cached[1]
    identity = await resolve_identity(
        request, db, request.app.state.gateway.settings, org_id=org_id
    )
    setattr(request.state, _STATE_KEY, (org_id, identity))
    return identity
