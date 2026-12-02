"""The proxied routes: a person's Canvas traffic to their own workspace.

``/api/*`` (except ``/api/edition/*``, which the gateway answers), ``/sockets/*``,
``/server_info``, ``/alive``, ``/health`` and ``/ready`` go to the workspace's ingress;
``/vscode`` and ``/vscode/*`` to its editor. Over HTTP and WebSocket alike, a request:

1. needs a valid session or API key (401, marked as a sign-in request);
2. when cookie-authenticated, must pass the cross-site checks for writes and handshakes (403);
3. needs an active org (403); nothing is started without one;
4. reaches the caller's own workspace in that org and no other. While it is not running, the
   answer is 503 with ``Retry-After`` and a start is triggered.
"""

import logging

from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, Response
from starlette.requests import HTTPConnection
from websockets.exceptions import InvalidHandshake, InvalidStatus

from ..db.models import Workspace
from ..rbac.csrf import CSRF_BLOCKED, check_ws_origin, enforce_csrf_form, enforce_csrf_json
from ..rbac.deps import NOT_AUTHENTICATED
from ..rbac.identity import RequestIdentity, resolve_identity
from ..workspaces.keys import session_key
from . import rules, ws_proxy
from .http_proxy import UpstreamFailed, UpstreamUnavailable, is_running
from .rules import Upstream

log = logging.getLogger("edition.proxy")

HTTP_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
INGRESS_PATHS = (
    "/api/{path:path}",
    "/sockets/{path:path}",
    "/server_info",
    "/alive",
    "/health",
    "/ready",
)
EDITOR_PATHS = ("/vscode", "/vscode/{path:path}")
NOT_ANSWERED = "The workspace did not answer"

router = APIRouter(include_in_schema=False)


async def caller(conn: HTTPConnection) -> RequestIdentity | None:
    """The caller, resolved in a database session that ends here: proxied traffic can run for
    minutes, and must hold no connection (nor, on SQLite, the write lock that touching the
    session takes)."""
    gateway = conn.app.state.gateway
    async with gateway.db() as db:
        return await resolve_identity(conn, db, gateway.settings)


def workspace_starting() -> JSONResponse:
    return JSONResponse(
        {"detail": rules.WORKSPACE_STARTING},
        status_code=503,
        headers={"Retry-After": str(rules.RETRY_AFTER_S)},
    )


async def ingress_http(request: Request) -> Response:
    return await proxy_http(request, Upstream.INGRESS)


async def editor_http(request: Request) -> Response:
    return await proxy_http(request, Upstream.EDITOR)


async def proxy_http(request: Request, upstream: Upstream) -> Response:
    path = request.url.path
    if upstream is Upstream.INGRESS and rules.is_edition_api(path):
        raise HTTPException(404)  # the gateway's own API: never forwarded, whatever the method
    if rules.has_dot_segment(path):
        raise HTTPException(400, "Invalid path")
    identity = await caller(request)
    if identity is None:
        raise HTTPException(401, NOT_AUTHENTICATED)
    if upstream is Upstream.INGRESS:
        enforce_csrf_json(request, identity)
    else:
        # The editor sends no marker header; its own cookie authenticates it upstream.
        enforce_csrf_form(request, identity)
    if identity.org is None:
        raise HTTPException(403, rules.NO_ACTIVE_ORG)
    if upstream is Upstream.INGRESS and (request.method, path) == (
        "POST",
        rules.WORKSPACE_SESSION_PATH,
    ):
        # Canvas asks the Agent Server for a cookie for workspace files, whose value would be
        # the workspace key. The gateway authenticates those requests itself, so it answers.
        return Response(status_code=204)
    gateway = request.app.state.gateway
    ws, state = await gateway.proxy.own_workspace(identity)
    if not is_running(state):
        return workspace_starting()
    try:
        base_url = await _upstream_base(gateway, ws, upstream)
        await gateway.workspaces.touch(ws.id)
        key = session_key(gateway.crypto, ws) if upstream is Upstream.INGRESS else None
        headers = rules.request_headers(request, upstream, key)
        return await gateway.proxy.forward(request, upstream, base_url, headers)
    except UpstreamUnavailable:
        # Its container stopped or died: a start recovers it (ensure_running notices).
        gateway.proxy.trigger_start(ws.id)
        return workspace_starting()
    except UpstreamFailed as exc:
        log.warning("Workspace %s did not answer: %s", ws.id, exc)
        return JSONResponse({"detail": NOT_ANSWERED}, status_code=502)


async def ingress_socket(websocket: WebSocket) -> None:
    await proxy_socket(websocket, Upstream.INGRESS)


async def editor_socket(websocket: WebSocket) -> None:
    await proxy_socket(websocket, Upstream.EDITOR)


async def proxy_socket(websocket: WebSocket, upstream: Upstream) -> None:
    if rules.has_dot_segment(websocket.url.path):
        await ws_proxy.deny(websocket, 400, "Invalid path")
        return
    try:
        identity = await caller(websocket)
    except HTTPException as exc:
        await ws_proxy.deny(websocket, exc.status_code, exc.detail)
        return
    if identity is None:
        await ws_proxy.deny(
            websocket, 401, NOT_AUTHENTICATED, {rules.LOGIN_HEADER: rules.LOGIN_VALUE}
        )
        return
    if identity.auth == "session" and not check_ws_origin(websocket):
        await ws_proxy.deny(websocket, 403, CSRF_BLOCKED)
        return
    if identity.org is None:
        await ws_proxy.deny(websocket, 403, rules.NO_ACTIVE_ORG)
        return
    gateway = websocket.app.state.gateway
    ws, state = await gateway.proxy.own_workspace(identity)
    if not is_running(state):
        await _deny_starting(websocket)
        return
    key = session_key(gateway.crypto, ws) if upstream is Upstream.INGRESS else None
    try:
        base_url = await _upstream_base(gateway, ws, upstream)
        connection = await ws_proxy.open_upstream(
            ws_proxy.upstream_url(base_url, websocket, upstream),
            rules.socket_headers(websocket, upstream, key),
            websocket,
        )
    except InvalidStatus as exc:
        # The workspace refused the handshake (the editor without its cookie, say): pass on
        # its status, unmarked, as for a relayed HTTP answer.
        await ws_proxy.deny(websocket, exc.response.status_code, "The workspace refused")
        return
    except (UpstreamUnavailable, OSError, TimeoutError):
        gateway.proxy.trigger_start(ws.id)
        await _deny_starting(websocket)
        return
    except InvalidHandshake as exc:
        log.warning("Workspace %s did not answer a socket: %s", ws.id, type(exc).__name__)
        await ws_proxy.deny(websocket, 502, NOT_ANSWERED)
        return
    async with connection:
        await websocket.accept(subprotocol=connection.subprotocol)
        await gateway.workspaces.touch(ws.id)
        await ws_proxy.relay(
            websocket,
            connection,
            auth_key=key,
            on_activity=lambda: gateway.workspaces.touch(ws.id),
        )


async def _deny_starting(websocket: WebSocket) -> None:
    await ws_proxy.deny(
        websocket, 503, rules.WORKSPACE_STARTING, {"Retry-After": str(rules.RETRY_AFTER_S)}
    )


async def _upstream_base(gateway, ws: Workspace, upstream: Upstream) -> str:
    driver = gateway.workspaces.driver
    try:
        if upstream is Upstream.INGRESS:
            return await driver.ingress_url(ws)
        return await driver.editor_url(ws)
    except Exception as exc:
        # Host mode reads the published port from Docker: gone with the container.
        log.warning("Workspace %s cannot be reached: %s", ws.id, type(exc).__name__)
        raise UpstreamUnavailable from None


for _path in INGRESS_PATHS:
    router.add_api_route(_path, ingress_http, methods=HTTP_METHODS)
for _path in EDITOR_PATHS:
    router.add_api_route(_path, editor_http, methods=HTTP_METHODS)
    router.add_api_websocket_route(_path, editor_socket)
router.add_api_websocket_route("/sockets/{path:path}", ingress_socket)
