"""Forwarding HTTP to a person's workspace, and what the proxy keeps across requests: one HTTP
client for every workspace upstream and the workspace starts it triggered."""

import asyncio
import logging
from http.cookiejar import Cookie, CookieJar
from urllib.parse import quote

import httpx
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse

from ..db.models import Workspace
from ..rbac.identity import RequestIdentity
from ..workspaces.manager import WorkspaceError, WorkspaceManager, WorkspaceState
from . import rules
from .rules import Upstream

log = logging.getLogger("edition.proxy")

CONNECT_TIMEOUT_S = 10.0


class UpstreamUnavailable(Exception):
    """The workspace could not be reached: it is not running (any more) or not listening yet."""


class UpstreamFailed(Exception):
    """The workspace was reached but did not answer the request."""


class KeepNoCookies(CookieJar):
    """A cookie jar that keeps nothing. The proxy only relays cookies between a browser and its
    workspace: a kept cookie would go out with later requests, other people's included, and in
    host mode every workspace is on 127.0.0.1, where cookies ignore the port."""

    def set_cookie(self, cookie: Cookie) -> None:
        pass

    def extract_cookies(self, response: object, request: object) -> None:
        pass


class WorkspaceProxy:
    """The proxy's shared state.

    ``client`` reaches every workspace upstream: never through an HTTP proxy from the
    environment, following no redirects, keeping no cookies, and with no read timeout, so event
    streams can stay open. ``own_workspace`` is the only way the proxy finds a workspace, and it
    starts the workspace in the background when it is not running.
    """

    def __init__(
        self, manager: WorkspaceManager, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.manager = manager
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._starts: dict[str, asyncio.Task] = {}

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                transport=self._transport,
                trust_env=False,
                cookies=KeepNoCookies(),
                follow_redirects=False,
                timeout=httpx.Timeout(CONNECT_TIMEOUT_S, read=None),
                # Streams hold their connection for as long as they run: no cap to wait on.
                limits=httpx.Limits(max_connections=None, max_keepalive_connections=20),
            )
        return self._client

    async def own_workspace(
        self, identity: RequestIdentity
    ) -> tuple[Workspace, WorkspaceState | None]:
        """The caller's own workspace in their org, created when missing, and its state. It is
        always ``(identity.user, identity.org)``: nothing in a request can pick another one.
        When it is not running, a start is triggered in the background."""
        assert identity.org is not None
        ws = await self.manager.get_or_create(identity.user, identity.org)
        state = await self.manager.status(ws.id)
        if not is_running(state):
            self.trigger_start(ws.id)
        return ws, state

    def trigger_start(self, ws_id: str) -> None:
        """Start the workspace in the background, one start per workspace at a time. A failure
        is logged here and recorded on the workspace row, which the status endpoint reports."""
        current = self._starts.get(ws_id)
        if current is not None and not current.done():
            return
        task = asyncio.create_task(self._start(ws_id), name=f"edition-proxy-start-{ws_id}")
        self._starts[ws_id] = task
        task.add_done_callback(lambda done: self._forget(ws_id, done))

    def _forget(self, ws_id: str, task: asyncio.Task) -> None:
        if self._starts.get(ws_id) is task:
            del self._starts[ws_id]

    async def _start(self, ws_id: str) -> None:
        # Only lock-taking path of the proxy: never called from a handler the workspace reaches.
        try:
            await self.manager.ensure_running(ws_id)
        except WorkspaceError as exc:
            # These messages are fixed strings, safe to log and to show.
            log.warning("Workspace %s did not start: %s", ws_id, exc)
        except Exception as exc:
            log.error("Workspace %s did not start: %s", ws_id, type(exc).__name__)

    async def aclose(self) -> None:
        """Cancel the waits for triggered starts (the starts themselves belong to the workspace
        manager) and close the HTTP client."""
        tasks = list(self._starts.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._starts.clear()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def forward(
        self,
        request: Request,
        upstream: Upstream,
        base_url: str,
        headers: list[tuple[str, str]],
    ) -> Response:
        """Send ``request`` to ``base_url`` with its raw path and query, streaming the body both
        ways as it comes. Raises ``UpstreamUnavailable`` when the workspace cannot be reached and
        ``UpstreamFailed`` when it does not answer."""
        target = httpx.URL(base_url).copy_with(raw_path=_raw_target(request, upstream))
        has_body = "content-length" in request.headers or "transfer-encoding" in request.headers
        outgoing = self.client.build_request(
            request.method,
            target,
            headers=headers,
            content=request.stream() if has_body else None,
        )
        try:
            answer = await self.client.send(outgoing, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise UpstreamUnavailable(type(exc).__name__) from None
        except httpx.HTTPError as exc:
            raise UpstreamFailed(type(exc).__name__) from None
        # The answer is the workspace's: the gateway must not mark its 401 as a sign-in request.
        request.scope[rules.RELAYED_SCOPE_KEY] = True
        response = StreamingResponse(
            _relay(answer),
            status_code=answer.status_code,
            background=BackgroundTask(answer.aclose),
        )
        response.raw_headers = rules.response_headers(
            answer.headers.raw, upstream, request.url.path
        )
        return response


def is_running(state: WorkspaceState | None) -> bool:
    return state is not None and state.status == "running"


def _raw_target(request: Request, upstream: Upstream) -> bytes:
    """The path as the client sent it (percent-encoding kept), and the query to send on."""
    raw_path = request.scope.get("raw_path") or quote(request.url.path).encode("ascii")
    query = rules.upstream_query(request.scope.get("query_string", b""), upstream)
    return raw_path + (b"?" + query.encode("latin-1") if query else b"")


async def _relay(answer: httpx.Response):
    """The upstream body as it arrives, untouched (still compressed if it was)."""
    try:
        async for chunk in answer.aiter_raw():
            yield chunk
    finally:
        await answer.aclose()
