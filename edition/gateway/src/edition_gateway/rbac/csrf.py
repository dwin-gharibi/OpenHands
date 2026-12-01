"""Cross-site request forgery checks for cookie-authenticated requests.

The ``openhands_auth`` cookie is ``SameSite=Lax``; these checks also stop same-site,
cross-origin pages and browsers that ignore SameSite. Requests authenticated with an API key
(``Authorization: Bearer``) are exempt: browsers never attach that header on their own.
Origins are compared as ``scheme://host[:port]`` against ``settings.allowed_origins``.
"""

from urllib.parse import urlsplit

from fastapi import HTTPException, Request, WebSocket, WebSocketException, status
from fastapi.requests import HTTPConnection

from .identity import RequestIdentity

CSRF_BLOCKED = "Cross-site request blocked"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalize_origin(value: str | None) -> str | None:
    """``scheme://host[:port]`` of an http(s) origin or URL, lowercased, default port dropped.

    None for anything else, including the opaque origin ``null``.
    """
    if not value:
        return None
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError:
        return None
    scheme, host = parts.scheme.lower(), parts.hostname
    if scheme not in _DEFAULT_PORTS or not host:
        return None
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    if port is None or port == _DEFAULT_PORTS[scheme]:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def enforce_csrf_json(request: Request, identity: RequestIdentity) -> None:
    """403 unless a cookie-authenticated unsafe request has an allowed ``Origin`` and an
    ``X-Requested-With`` or ``X-Session-API-Key`` header.

    A custom header forces a CORS preflight, which the gateway never grants to other origins.
    ``X-Session-API-Key`` only serves as that signal here; it is never a credential.
    """
    if request.method in SAFE_METHODS or identity.auth != "session":
        return
    headers = request.headers
    marked = bool(headers.get("x-requested-with") or headers.get("x-session-api-key"))
    if not (marked and _is_allowed(request, headers.get("origin"))):
        raise HTTPException(status.HTTP_403_FORBIDDEN, CSRF_BLOCKED)


def enforce_csrf_form(request: Request, identity: RequestIdentity | None = None) -> None:
    """403 unless an HTML form post's ``Origin`` is allowed; with no ``Origin`` header, the
    ``Referer``'s origin. For the sign-in, sign-out and invitation forms, signed in or not."""
    if request.method in SAFE_METHODS or (identity is not None and identity.auth == "api_key"):
        return
    origin = request.headers.get("origin")
    if origin is None:
        origin = request.headers.get("referer")
    if not _is_allowed(request, origin):
        raise HTTPException(status.HTTP_403_FORBIDDEN, CSRF_BLOCKED)


def check_ws_origin(websocket: WebSocket) -> bool:
    """True when a WebSocket upgrade's ``Origin`` is allowed.

    Required for cookie-authenticated upgrades; on False the caller closes the handshake with
    1008 (policy violation), which is what ``enforce_ws_origin`` does.
    """
    return _is_allowed(websocket, websocket.headers.get("origin"))


def enforce_ws_origin(websocket: WebSocket, identity: RequestIdentity) -> None:
    """Call before ``accept()``. A cookie-authenticated upgrade without an allowed ``Origin``
    raises ``WebSocketException(1008)``, and Starlette closes the handshake with that code.
    API-key upgrades are exempt."""
    if identity.auth == "session" and not check_ws_origin(websocket):
        raise WebSocketException(status.WS_1008_POLICY_VIOLATION, CSRF_BLOCKED)


def _is_allowed(conn: HTTPConnection, origin: str | None) -> bool:
    candidate = normalize_origin(origin)
    allowed = conn.app.state.gateway.settings.allowed_origins
    return candidate is not None and candidate in {normalize_origin(o) for o in allowed}
