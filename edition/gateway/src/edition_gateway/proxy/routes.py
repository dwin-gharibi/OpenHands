"""The proxied routes: a person's Canvas traffic to their own workspace.

``/api/*`` (except ``/api/edition/*``, which the gateway answers), ``/sockets/*``,
``/server_info``, ``/alive``, ``/health`` and ``/ready`` go to the workspace's ingress;
``/vscode`` and ``/vscode/*`` to its editor, when the editor is enabled (404 otherwise). Over
HTTP and WebSocket alike, a request:

1. needs a valid session or API key (401, marked as a sign-in request);
2. when cookie-authenticated, must pass the cross-site checks for writes and handshakes (403);
3. needs an active org (403); nothing is started without one;
4. reaches the caller's own workspace in that org and no other. While it is not running, the
   answer is 503 with ``Retry-After`` and a start is triggered; right after a failed start, the
   answer reports the failure and nothing starts until the cool-down ends or the person retries.
   When a running workspace cannot be reached, its ingress gets a liveness check: if that fails
   too, the workspace is reported as not answering (503) and a start is triggered, else only
   this request failed (502). Either way it is not touched: activity is recorded only once the
   workspace answers, and recording it never fails the answer.

The gateway answers the Canvas extension API itself, and refuses service worker scripts from the
ingress or at exactly ``/vscode`` (``rules``): none of these is ever forwarded.
"""

import logging
import math

from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, Response
from starlette.requests import HTTPConnection
from websockets.exceptions import InvalidHandshake, InvalidStatus

from ..db.models import Workspace
from ..rbac.csrf import CSRF_BLOCKED, check_ws_origin, enforce_csrf_form, enforce_csrf_json
from ..rbac.deps import NOT_AUTHENTICATED
from ..rbac.identity import RequestIdentity, resolve_identity
from ..workspaces.keys import session_key
from ..workspaces.manager import START_FAILED, WorkspaceState
from . import rules, ws_proxy
from .http_proxy import UpstreamFailed, UpstreamUnavailable, cool_down_left, is_running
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
NOT_FOUND = "Not Found"

router = APIRouter(include_in_schema=False)


async def caller(conn: HTTPConnection) -> RequestIdentity | None:
    """The caller, resolved in a database session that ends here: proxied traffic can run for
    minutes, and must hold no connection (nor, on SQLite, the write lock that touching the
    session takes)."""
    gateway = conn.app.state.gateway
    async with gateway.db() as db:
        return await resolve_identity(conn, db, gateway.settings)


def answer(status_code: int, detail: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status_code, headers=headers)


def not_ready(state: WorkspaceState | None) -> JSONResponse:
    """503 while the workspace is not running: starting, or, right after a failed start, the
    failure and how long until traffic may start it again."""
    wait = cool_down_left(state)
    if wait and state is not None:
        return JSONResponse(
            {"detail": state.error or START_FAILED, "status": "error"},
            status_code=503,
            headers={"Retry-After": str(math.ceil(wait))},
        )
    return answer(503, rules.WORKSPACE_STARTING, {"Retry-After": str(rules.RETRY_AFTER_S)})


def not_answering() -> JSONResponse:
    """503 for a running workspace that did not answer."""
    return JSONResponse(
        {"detail": rules.WORKSPACE_NOT_ANSWERING, "status": "running"},
        status_code=503,
        headers={"Retry-After": str(rules.RETRY_AFTER_S)},
    )


def extensions_answer(request: Request) -> Response:
    """The Canvas extension API, answered by the gateway: Canvas would run an extension's code
    in this origin, and the agent can write it. Canvas polls the listing, which is empty, so it
    never asks for a bundle; everything else is refused."""
    if request.method in ("GET", "HEAD") and rules.is_extensions_listing(request.url.path):
        return JSONResponse(rules.EMPTY_EXTENSIONS_LISTING)
    return answer(403, rules.EXTENSIONS_REFUSED)


def editor_enabled(conn: HTTPConnection) -> bool:
    return conn.app.state.gateway.settings.editor_enabled


async def ingress_http(request: Request) -> Response:
    return await proxy_http(request, Upstream.INGRESS)


async def editor_http(request: Request) -> Response:
    if not editor_enabled(request):
        raise HTTPException(404)
    return await proxy_http(request, Upstream.EDITOR)


async def proxy_http(request: Request, upstream: Upstream) -> Response:
    path = request.url.path
    if upstream is Upstream.INGRESS and rules.is_edition_api(path):
        raise HTTPException(404)  # the gateway's own API: never forwarded, whatever the method
    if rules.has_dot_segment(path):
        raise HTTPException(400, "Invalid path")
    refused = rules.refusal(request, upstream)
    if refused is not None:
        return answer(403, refused)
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
    if upstream is Upstream.INGRESS and rules.is_extensions_api(path):
        return extensions_answer(request)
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
        return not_ready(state)
    try:
        base_url = await _upstream_base(gateway, ws, upstream)
        key = session_key(gateway.crypto, ws) if upstream is Upstream.INGRESS else None
        headers = rules.request_headers(request, upstream, key)
        response = await gateway.proxy.forward(request, upstream, base_url, headers)
    except UpstreamUnavailable:
        return await _unanswered(gateway, ws, state)
    except UpstreamFailed as exc:
        log.warning("Workspace %s did not answer: %s", ws.id, exc)
        return answer(502, NOT_ANSWERED)
    gateway.proxy.answered(ws.id)
    await _record_activity(gateway, ws.id)
    return response


async def ingress_socket(websocket: WebSocket) -> None:
    await proxy_socket(websocket, Upstream.INGRESS)


async def editor_socket(websocket: WebSocket) -> None:
    if not editor_enabled(websocket):
        await ws_proxy.deny(websocket, answer(404, NOT_FOUND))
        return
    await proxy_socket(websocket, Upstream.EDITOR)


async def proxy_socket(websocket: WebSocket, upstream: Upstream) -> None:
    if rules.has_dot_segment(websocket.url.path):
        await ws_proxy.deny(websocket, answer(400, "Invalid path"))
        return
    try:
        identity = await caller(websocket)
    except HTTPException as exc:
        await ws_proxy.deny(websocket, answer(exc.status_code, exc.detail))
        return
    if identity is None:
        login = {rules.LOGIN_HEADER: rules.LOGIN_VALUE}
        await ws_proxy.deny(websocket, answer(401, NOT_AUTHENTICATED, login))
        return
    if identity.auth == "session" and not check_ws_origin(websocket):
        await ws_proxy.deny(websocket, answer(403, CSRF_BLOCKED))
        return
    if identity.org is None:
        await ws_proxy.deny(websocket, answer(403, rules.NO_ACTIVE_ORG))
        return
    gateway = websocket.app.state.gateway
    ws, state = await gateway.proxy.own_workspace(identity)
    if not is_running(state):
        await ws_proxy.deny(websocket, not_ready(state))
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
        await ws_proxy.deny(websocket, answer(exc.response.status_code, "The workspace refused"))
        return
    except (UpstreamUnavailable, OSError, TimeoutError):
        await ws_proxy.deny(websocket, await _unanswered(gateway, ws, state))
        return
    except InvalidHandshake as exc:
        log.warning("Workspace %s did not answer a socket: %s", ws.id, type(exc).__name__)
        await ws_proxy.deny(websocket, answer(502, NOT_ANSWERED))
        return
    gateway.proxy.answered(ws.id)
    async with connection:
        await websocket.accept(subprotocol=connection.subprotocol)
        await _record_activity(gateway, ws.id)
        await ws_proxy.relay(
            websocket,
            connection,
            auth_key=key,
            on_activity=lambda: gateway.workspaces.touch(ws.id),
        )


async def _unanswered(gateway, ws: Workspace, state: WorkspaceState | None) -> JSONResponse:
    """The answer to a request a running workspace did not take. When its ingress fails the
    liveness check too, it is remembered as not answering, and started: a stopped or dead
    container, or (Docker mode) a lost network attachment, recovers that way. A container that
    runs but does not answer needs a restart (``POST /api/edition/v1/workspace/restart``)."""
    if await gateway.proxy.alive(ws):
        return answer(502, NOT_ANSWERED)
    gateway.proxy.did_not_answer(ws.id, state)
    gateway.proxy.trigger_start(ws.id)
    return not_answering()


async def _record_activity(gateway, ws_id: str) -> None:
    """The workspace answered: record it, without ever failing the answer."""
    try:
        await gateway.workspaces.touch(ws_id)
    except Exception as exc:
        log.warning("Could not record workspace activity: %s", type(exc).__name__)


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
