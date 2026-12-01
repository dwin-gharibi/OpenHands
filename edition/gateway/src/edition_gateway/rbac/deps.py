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
from .identity import RequestIdentity, resolve_identity
from .permissions import OrgPermission

NOT_AUTHENTICATED = "Not authenticated"
ORG_PATH_PARAM = "org_id"
_STATE_KEY = "edition_identity"


async def optional_identity(
    request: Request, db: Annotated[AsyncSession, Depends(get_db)]
) -> RequestIdentity | None:
    """The caller's identity or None, resolved once per request (cached on ``request.state``).

    Does not check CSRF: a route taking unsafe methods with it (the sign-in and invitation
    forms) must call ``enforce_csrf_form`` or ``enforce_csrf_json`` itself.
    """
    try:
        return getattr(request.state, _STATE_KEY)
    except AttributeError:
        pass
    identity = await resolve_identity(
        request,
        db,
        request.app.state.gateway.settings,
        org_id=request.path_params.get(ORG_PATH_PARAM),
    )
    setattr(request.state, _STATE_KEY, identity)
    return identity


async def current_identity(
    request: Request,
    identity: Annotated[RequestIdentity | None, Depends(optional_identity)],
) -> RequestIdentity:
    """The caller's identity: 401 without one.

    Cookie-authenticated unsafe requests must also pass ``enforce_csrf_json`` (403 otherwise),
    so JSON API routes are protected without further code.
    """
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
