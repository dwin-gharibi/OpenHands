"""Forwarding HTTP to a person's workspace, and what the proxy keeps across requests: one HTTP
client for every workspace upstream and the workspace starts it triggered."""

import asyncio
import logging
from datetime import datetime, timedelta
from urllib.parse import quote

import httpx
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse

from ..db.models import Workspace
from ..identity import clock
from ..rbac.identity import RequestIdentity
from ..workspaces.http_client import KeepNoCookies
from ..workspaces.manager import WorkspaceError, WorkspaceManager, WorkspaceState
from . import rules
from .rules import Upstream

log = logging.getLogger("edition.proxy")

CONNECT_TIMEOUT_S = 10.0
# After a failed start, traffic does not start the workspace again for this long; the person's
# explicit "Try again" (POST /workspace/start) still does at once.
START_RETRY_COOL_DOWN_S = 60.0
# A running workspace that did not answer is reported as such for at most this long, and only
# while its ingress also fails this liveness check.
NOT_ANSWERING_FOR = timedelta(seconds=30)
ALIVE_PATH = "/alive"
ALIVE_TIMEOUT_S = 2.0


class UpstreamUnavailable(Exception):
    """The workspace could not be reached: it is not running (any more) or not listening yet."""


class UpstreamFailed(Exception):
    """The workspace was reached but did not answer the request."""


class WorkspaceProxy:
    """The proxy's shared state.

    ``client`` reaches every workspace upstream: never through an HTTP proxy from the
    environment, following no redirects, keeping no cookies, and with no read timeout, so event
    streams can stay open. ``own_workspace`` is the only way the proxy finds a workspace, and it
    starts the workspace in the background when it is not running (but not again right after a
    failed start).

    A running workspace the proxy could not reach, and whose ingress then failed a liveness
    check, is remembered as not answering: for that run only, for at most ``NOT_ANSWERING_FOR``,
    and until a request gets through or a liveness check passes. Only a restart helps when its
    container still runs.
    """

    def __init__(
        self, manager: WorkspaceManager, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.manager = manager
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._starts: dict[str, asyncio.Task] = {}
        self._restarts: dict[str, asyncio.Task] = {}
        # Workspace id -> (when the run that did not answer began, when it did not answer).
        self._not_answering: dict[str, tuple[datetime | None, datetime]] = {}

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
        self, identity: RequestIdentity, *, start: bool = True, retry: bool = False
    ) -> tuple[Workspace, WorkspaceState | None]:
        """The caller's own workspace in their org, created when missing, and its state. It is
        always ``(identity.user, identity.org)``: nothing in a request can pick another one.

        When it is not running and ``start``, a start is triggered in the background, except
        within ``START_RETRY_COOL_DOWN_S`` of a failed start; ``retry`` (the person asked)
        starts it all the same."""
        assert identity.org is not None
        ws = await self.manager.get_or_create(identity.user, identity.org)
        state = await self.manager.status(ws.id)
        if start and not is_running(state) and (retry or not cool_down_left(state)):
            self.trigger_start(ws.id)
        return ws, state

    def not_answering(self, ws_id: str, state: WorkspaceState | None) -> bool:
        """Whether this run of a running workspace is remembered as not answering."""
        noted = self._not_answering.get(ws_id)
        if noted is None or not is_running(state):
            return False
        since, when = noted
        expired = clock.utcnow() - when > NOT_ANSWERING_FOR
        if expired or since != state.since:  # type: ignore[union-attr]
            self.answered(ws_id)
            return False
        return True

    async def still_not_answering(self, ws_id: str, state: WorkspaceState | None) -> bool:
        """``not_answering``, checked again: a liveness check that passes forgets it."""
        if not self.not_answering(ws_id, state):
            return False
        ws = await self.manager.get(ws_id)
        if ws is not None and await self.alive(ws):
            self.answered(ws_id)
            return False
        return True

    async def alive(self, ws: Workspace) -> bool:
        """Whether the workspace's ingress answers ``GET /alive`` within ``ALIVE_TIMEOUT_S``."""
        try:
            base_url = await self.manager.driver.ingress_url(ws)
            answer = await self.client.get(
                base_url.rstrip("/") + ALIVE_PATH,
                headers=self.manager.workspace_headers(ws),
                timeout=ALIVE_TIMEOUT_S,
            )
        except Exception:
            return False
        return answer.status_code == 200

    def did_not_answer(self, ws_id: str, state: WorkspaceState | None) -> None:
        self._not_answering[ws_id] = (state.since if state is not None else None, clock.utcnow())

    def answered(self, ws_id: str) -> None:
        self._not_answering.pop(ws_id, None)

    def trigger_start(self, ws_id: str) -> None:
        """Start the workspace in the background, one start per workspace at a time. A failure
        is logged here and recorded on the workspace row, which the status endpoint reports."""
        self._spawn(self._starts, ws_id, self._start(ws_id), "start")

    def trigger_restart(self, ws_id: str) -> None:
        """Stop the workspace if it runs or starts, then start it again, in the background and
        once at a time; its keys and volumes stay. For a running workspace that does not answer,
        whose container a start would leave as it is."""
        self._spawn(self._restarts, ws_id, self._restart(ws_id), "restart")

    def _spawn(self, tasks: dict[str, asyncio.Task], ws_id: str, work, kind: str) -> None:
        current = tasks.get(ws_id)
        if current is not None and not current.done():
            work.close()
            return
        task = asyncio.create_task(work, name=f"edition-proxy-{kind}-{ws_id}")
        tasks[ws_id] = task
        task.add_done_callback(lambda done: _forget(tasks, ws_id, done))

    async def _start(self, ws_id: str) -> None:
        # Lock-taking paths of the proxy: never reached from a handler the workspace calls.
        try:
            await self.manager.ensure_running(ws_id)
        except WorkspaceError as exc:
            # These messages are fixed strings, safe to log and to show.
            log.warning("Workspace %s did not start: %s", ws_id, exc)
        except Exception as exc:
            log.error("Workspace %s did not start: %s", ws_id, type(exc).__name__)

    async def _restart(self, ws_id: str) -> None:
        try:
            ws = await self.manager.get(ws_id)
            if ws is not None and ws.status in ("running", "starting"):
                await self.manager.stop(ws)
            self.answered(ws_id)
        except Exception as exc:
            log.error("Workspace %s could not be stopped: %s", ws_id, type(exc).__name__)
        await self._start(ws_id)

    async def aclose(self) -> None:
        """Cancel the waits for triggered starts and restarts (a start itself belongs to the
        workspace manager) and close the HTTP client."""
        tasks = [*self._starts.values(), *self._restarts.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._starts.clear()
        self._restarts.clear()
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


def _forget(tasks: dict[str, asyncio.Task], ws_id: str, task: asyncio.Task) -> None:
    if tasks.get(ws_id) is task:
        del tasks[ws_id]


def cool_down_left(state: WorkspaceState | None) -> float:
    """Seconds before traffic may start a workspace whose start failed (0: it may now)."""
    if state is None or state.status != "error" or state.since is None:
        return 0.0
    elapsed = (clock.utcnow() - state.since).total_seconds()
    return max(0.0, START_RETRY_COOL_DOWN_S - elapsed)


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
