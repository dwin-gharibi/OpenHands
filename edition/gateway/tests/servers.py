"""Real-port servers: the gateway's public app and stand-ins for a workspace's ingress (:8000)
and editor (:8001), each on 127.0.0.1 with an ephemeral port in the test's event loop. The
stand-ins record every request, header and WebSocket frame that reaches them."""

import asyncio
import contextlib
import json
import socket
from collections.abc import Iterator
from dataclasses import dataclass, field

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocket

from fakes import FakeDriver, FakeIngress

LOOPBACK = "127.0.0.1"
HTTP_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
# The cookie the editor (code-server proxy) mints from ``?tkn=``; its name is a hash of the port.
EDITOR_COOKIE = "openhands_editor_0123456789abcdef"
SSE_EVENTS = 3
SSE_GAP_S = 0.3
# What an ingress may add to any answer; the gateway must not pass them to the browser (not even
# a cookie named like the editor's: only the editor may set those).
UPSTREAM_EXTRA_HEADERS = (
    (b"set-cookie", b"upstream_tracker=1; Path=/"),
    (b"set-cookie", b"oh_workspace_session_key=minted; Path=/api/conversations; HttpOnly"),
    (b"set-cookie", f"{EDITOR_COOKIE}=from-the-ingress; Path=/".encode()),
    (b"access-control-allow-origin", b"http://evil.example"),
    (b"access-control-allow-credentials", b"true"),
)
# Paths of the Agent Server API the workspace manager calls while starting a workspace.
AGENT_SERVER_PREFIXES = (
    "/api/automation/",
    "/api/profiles",
    "/api/agent-profiles",
    "/api/conversations/count",
)


def bind_loopback() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((LOOPBACK, 0))
    return sock


class _Server(uvicorn.Server):
    """uvicorn without signal handlers: several run at once inside pytest's event loop."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


class RealServer:
    """Serves an ASGI app on a loopback socket in the running event loop (no lifespan).
    ``options`` are passed to ``uvicorn.Config``."""

    def __init__(self, app: ASGIApp, sock: socket.socket | None = None, **options: object) -> None:
        self.app = app
        self.sock = sock or bind_loopback()
        self.port: int = self.sock.getsockname()[1]
        self.options = options
        self._server: _Server | None = None
        self._task: asyncio.Task | None = None

    @property
    def url(self) -> str:
        return f"http://{LOOPBACK}:{self.port}"

    @property
    def ws_url(self) -> str:
        return f"ws://{LOOPBACK}:{self.port}"

    async def __aenter__(self) -> "RealServer":
        config = uvicorn.Config(
            self.app,
            lifespan="off",
            log_level="warning",
            timeout_graceful_shutdown=1,
            **self.options,
        )
        self._server = _Server(config)
        self._task = asyncio.create_task(self._server.serve(sockets=[self.sock]))
        while not self._server.started:
            if self._task.done():
                self._task.result()
                raise RuntimeError("the server stopped while starting")
            await asyncio.sleep(0.005)
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._server is not None and self._task is not None
        self._server.should_exit = True
        await self._task


# --- what reached an upstream -----------------------------------------------------------------


@dataclass
class Seen:
    """A request (or WebSocket handshake) as it reached an upstream."""

    method: str
    path: str
    raw_path: str
    query: str
    headers: list[tuple[str, str]]
    body: bytes = b""

    def header(self, name: str) -> str | None:
        values = self.headers_named(name)
        return values[0] if values else None

    def headers_named(self, name: str) -> list[str]:
        return [value for key, value in self.headers if key == name.lower()]


@dataclass
class SeenSocket(Seen):
    frames: list[str | bytes] = field(default_factory=list)
    closed_with: int | None = None


def _seen(conn: Request | WebSocket, method: str, body: bytes = b"") -> Seen:
    return Seen(
        method=method,
        path=conn.url.path,
        raw_path=conn.scope["raw_path"].decode("latin-1"),
        query=conn.scope["query_string"].decode("latin-1"),
        headers=[(k.decode("latin-1"), v.decode("latin-1")) for k, v in conn.headers.raw],
        body=body,
    )


def _with_headers(app: ASGIApp, extra: tuple[tuple[bytes, bytes], ...]) -> ASGIApp:
    """``app`` with ``extra`` appended to every HTTP response."""

    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return

        async def send_with(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        await app(scope, receive, send_with)

    return wrapped


def _as_told(request: Request) -> Response:
    """An answer built from the query: ``status``, ``type`` (Content-Type), ``body``, and any
    number of ``header=Name: value``."""
    params = request.query_params
    response = Response(
        params.get("body", ""),
        status_code=int(params.get("status", "200")),
        media_type=params.get("type", "application/json"),
    )
    for header in params.getlist("header"):
        name, _, value = header.partition(":")
        response.raw_headers.append((name.strip().lower().encode(), value.strip().encode()))
    return response


class Upstream(RealServer):
    """A recording stand-in for one of a workspace's servers."""

    def __init__(self, name: str, app: ASGIApp) -> None:
        self.name = name
        self.requests: list[Seen] = []
        self.sockets: list[SeenSocket] = []
        super().__init__(app)

    def seen(self, path: str) -> list[Seen]:
        return [r for r in self.requests if r.path == path]

    async def _echo_socket(self, websocket: WebSocket) -> None:
        """Record the handshake and every frame; echo text frames as JSON naming this server.
        The text frame ``close:<code>`` makes this side close with that code, and ``big:<n>``
        makes it send a text frame of ``n`` characters."""
        seen = SeenSocket(**vars(_seen(websocket, "WEBSOCKET")))
        self.sockets.append(seen)
        subprotocols = websocket.scope.get("subprotocols") or []
        await websocket.accept(subprotocol=subprotocols[0] if subprotocols else None)
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                seen.closed_with = message.get("code", 1000)
                return
            frame = message["text"] if message.get("text") is not None else message["bytes"]
            seen.frames.append(frame)
            if isinstance(frame, str) and frame.startswith("close:"):
                seen.closed_with = int(frame.removeprefix("close:"))
                await websocket.close(seen.closed_with, "closed by the upstream")
                return
            if isinstance(frame, str) and frame.startswith("big:"):
                await websocket.send_text("x" * int(frame.removeprefix("big:")))
            elif isinstance(frame, str):
                await websocket.send_text(json.dumps({"server": self.name, "echo": frame}))
            else:
                await websocket.send_bytes(frame)


class FakeIngressServer(Upstream):
    """A workspace's ingress (:8000) on a real port.

    The Agent Server endpoints the workspace manager calls while starting a workspace (readiness,
    LLM profiles) are answered by a ``fakes.FakeIngress`` behind it. Every HTTP answer also sets
    cookies and permissive CORS headers (``UPSTREAM_EXTRA_HEADERS``), as an upstream might.
    Test endpoints:

    - ``/alive``, ``/health``, ``/ready``, ``/server_info``: JSON naming this server and the path;
    - ``/api/echo/...``: the request as received;
    - ``/api/respond``: an answer as the query describes it (``_as_told``);
    - ``/api/stream``: ``SSE_EVENTS`` server-sent events, ``SSE_GAP_S`` apart;
    - ``/api/conversations/{id}/workspace[/...]``: an agent-written file (``_workspace_file``);
    - WebSocket ``/sockets/...``: see ``Upstream._echo_socket``.
    """

    def __init__(self, name: str) -> None:
        self.agent = FakeIngress()
        app = Starlette(
            routes=[
                WebSocketRoute("/sockets/{rest:path}", self._echo_socket),
                Route("/{rest:path}", self._http, methods=HTTP_METHODS),
            ]
        )
        super().__init__(name, _with_headers(app, UPSTREAM_EXTRA_HEADERS))

    async def _http(self, request: Request) -> Response:
        body = await request.body()
        seen = _seen(request, request.method, body)
        self.requests.append(seen)
        path = request.url.path
        if path in ("/alive", "/health", "/ready", "/server_info"):
            return JSONResponse({"server": self.name, "path": path})
        if path.startswith(AGENT_SERVER_PREFIXES):
            return await self._agent_server(request, seen)
        if path.startswith("/api/echo/"):
            return JSONResponse(
                {
                    "server": self.name,
                    "method": seen.method,
                    "path": seen.path,
                    "query": seen.query,
                    "body": body.decode(),
                }
            )
        if path == "/api/respond":
            return _as_told(request)
        if path == "/api/stream":
            return StreamingResponse(
                self._events(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache"},
            )
        parts = path.split("/")
        if parts[1:3] == ["api", "conversations"] and parts[4:5] == ["workspace"]:
            return self._workspace_file(request)
        return JSONResponse({"detail": f"no route {request.method} {path}"}, status_code=404)

    @staticmethod
    def _workspace_file(request: Request) -> Response:
        """An agent-written file: a PDF for ``*.pdf``, else an HTML page. ``?also=<type>`` adds
        a second Content-Type header, ``?connection=<names>`` a ``Connection`` header."""
        if request.url.path.endswith(".pdf"):
            response = Response(b"%PDF-1.4\n%%EOF\n", media_type="application/pdf")
        else:
            response = Response(
                '<!doctype html><script>fetch("/api/edition/v1/me")</script>',
                media_type="text/html",
                headers={"Content-Security-Policy": "default-src *"},
            )
        if "also" in request.query_params:
            response.raw_headers.append((b"content-type", request.query_params["also"].encode()))
        if "connection" in request.query_params:
            response.raw_headers.append(
                (b"connection", request.query_params["connection"].encode())
            )
        return response

    async def _agent_server(self, request: Request, seen: Seen) -> Response:
        target = f"http://{self.name}{seen.raw_path}" + (f"?{seen.query}" if seen.query else "")
        answer = await self.agent.transport.handle_async_request(
            httpx.Request(request.method, target, headers=seen.headers, content=seen.body)
        )
        await answer.aread()
        return Response(
            answer.content,
            status_code=answer.status_code,
            media_type=answer.headers.get("content-type"),
        )

    @staticmethod
    async def _events():
        for n in range(SSE_EVENTS):
            if n:
                await asyncio.sleep(SSE_GAP_S)
            yield f"data: {n}\n\n".encode()


class FakeEditorServer(Upstream):
    """A workspace's editor (:8001) on a real port, standing in for the code-server proxy.

    ``/vscode/...?tkn=...`` answers 303 with the editor cookie and a stray non-editor cookie;
    ``/vscode/respond`` answers as its query describes (``_as_told``). Other requests answer
    with what they carried; WebSockets: see ``Upstream._echo_socket``.
    """

    def __init__(self, name: str) -> None:
        app = Starlette(
            routes=[
                WebSocketRoute("/vscode/{rest:path}", self._echo_socket),
                Route("/{rest:path}", self._http, methods=HTTP_METHODS),
            ]
        )
        super().__init__(name, app)

    async def _http(self, request: Request) -> Response:
        seen = _seen(request, request.method, await request.body())
        self.requests.append(seen)
        if seen.path == "/vscode/respond":
            return _as_told(request)
        if "tkn" in request.query_params:
            response = Response(status_code=303, headers={"Location": "/vscode/"})
            response.raw_headers += [
                (b"set-cookie", f"{EDITOR_COOKIE}=digest; Path=/vscode; HttpOnly".encode()),
                (b"set-cookie", b"editor_tracker=1; Path=/"),
            ]
            return response
        return JSONResponse({"server": self.name, "path": seen.path})


class PortDriver(FakeDriver):
    """A FakeDriver whose workspaces are reached on real ports: per person, an ingress and an
    editor stand-in. A person without a route has no reachable workspace (KeyError)."""

    def __init__(self) -> None:
        super().__init__()
        self.upstreams: dict[str, tuple[str, str]] = {}

    def route(self, user_id: str, ingress: Upstream, editor: Upstream) -> None:
        self.upstreams[user_id] = (ingress.url, editor.url)

    async def ingress_url(self, ws) -> str:
        return self.upstreams[ws.user_id][0]

    async def editor_url(self, ws) -> str:
        return self.upstreams[ws.user_id][1]
