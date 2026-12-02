"""Forwarding WebSockets to a person's workspace.

The upstream connection opens first, so a workspace that refuses or cannot be reached refuses
the browser's handshake too. Then the browser's socket is accepted with the upstream's
subprotocol, frames are pumped both ways, and when either side closes the other is closed with
the same code.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from time import monotonic

import httpx
from starlette.responses import Response
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed
from websockets.typing import Origin, Subprotocol

from ..workspaces.manager import TOUCH_INTERVAL_S
from . import rules

log = logging.getLogger("edition.proxy")

OPEN_TIMEOUT_S = 10.0
# The largest message relayed either way (as the Agent Server's own uvicorn accepts), and how
# many received messages may wait unread per connection: a workspace cannot make the gateway
# hold more than a few of them in memory. ``__main__`` sets the same for the browser side.
MAX_FRAME_BYTES = 16 * 1024 * 1024
MAX_QUEUE = 4
# Close codes an endpoint may send (RFC 6455 section 7.4); others are replaced when relayed.
_SENDABLE_CODES = frozenset(
    {1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011, 1012, 1013, 1014}
)


def upstream_url(base_url: str, websocket: WebSocket, upstream: rules.Upstream) -> str:
    """``ws(s)://`` at the workspace, with the client's raw path and query as sent on."""
    base = httpx.URL(base_url)
    scheme = "wss" if base.scheme == "https" else "ws"
    raw_path = websocket.scope.get("raw_path") or websocket.url.path.encode()
    query = rules.upstream_query(websocket.scope.get("query_string", b""), upstream)
    return f"{scheme}://{base.netloc.decode('ascii')}{raw_path.decode('latin-1')}" + (
        f"?{query}" if query else ""
    )


async def open_upstream(
    url: str, headers: list[tuple[str, str]], websocket: WebSocket
) -> ClientConnection:
    """Connect to the workspace with the browser's ``Origin`` and requested subprotocols. Never
    through an HTTP proxy from the environment. Raises ``websockets`` handshake errors,
    ``OSError`` and ``TimeoutError``."""
    origin = websocket.headers.get("origin")
    subprotocols = [Subprotocol(p) for p in websocket.scope.get("subprotocols", [])]
    return await connect(
        url,
        additional_headers=headers,
        origin=Origin(origin) if origin else None,
        subprotocols=subprotocols or None,
        proxy=None,
        open_timeout=OPEN_TIMEOUT_S,
        max_size=MAX_FRAME_BYTES,
        max_queue=MAX_QUEUE,
    )


async def deny(websocket: WebSocket, response: Response) -> None:
    """Refuse the handshake with an HTTP answer (a close where the server cannot send one)."""
    try:
        await websocket.send_denial_response(response)
    except RuntimeError:
        await websocket.close(code=1013 if response.status_code == 503 else 1008)


async def relay(
    client: WebSocket,
    upstream: ClientConnection,
    *,
    auth_key: str | None,
    on_activity: Callable[[], Awaitable[None]],
) -> None:
    """Pump frames between an accepted client socket and the upstream until either side closes,
    then close the other with the same code. With ``auth_key``, the client's first text frame,
    when it is an auth frame, is sent on carrying that key. ``on_activity`` runs at most once a
    ``TOUCH_INTERVAL_S`` while frames flow."""
    activity = _Activity(on_activity)
    closing = _UpstreamClosing()
    to_upstream = asyncio.create_task(
        _client_to_upstream(client, upstream, auth_key, activity, closing)
    )
    to_client = asyncio.create_task(_upstream_to_client(client, upstream, activity, closing))
    pumps = (to_upstream, to_client)
    try:
        done, _ = await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in pumps:
            task.cancel()
        await asyncio.gather(*pumps, return_exceptions=True)
    client_code = to_upstream.result() if to_upstream in done else None
    if client_code is not None:
        await upstream.close(_sendable(client_code, 1000))
        return
    await upstream.close()
    if client.application_state == WebSocketState.CONNECTED:
        try:
            await client.close(*closing.for_client(upstream))
        except (RuntimeError, WebSocketDisconnect):
            pass  # the client went away meanwhile


class _UpstreamClosing:
    """How the upstream connection ended, to close the client the same way."""

    def __init__(self) -> None:
        self.error: ConnectionClosed | None = None

    def for_client(self, upstream: ClientConnection) -> tuple[int, str | None]:
        # The workspace's own close frame; else the one the gateway sent (1009 for a message
        # over the size limit, say), as websockets fails such a connection without waiting.
        frame = (self.error.rcvd or self.error.sent) if self.error is not None else None
        if frame is not None:
            return _sendable(frame.code, 1011), frame.reason or None
        return _sendable(upstream.close_code, 1011), upstream.close_reason or None


class _Activity:
    def __init__(self, on_activity: Callable[[], Awaitable[None]]) -> None:
        self._on_activity = on_activity
        self._last = monotonic()  # the connection was touched when it opened

    async def seen(self) -> None:
        now = monotonic()
        if now - self._last < TOUCH_INTERVAL_S:
            return
        self._last = now
        try:
            await self._on_activity()
        except Exception as exc:
            log.warning("Could not record workspace activity: %s", type(exc).__name__)


async def _client_to_upstream(
    client: WebSocket,
    upstream: ClientConnection,
    auth_key: str | None,
    activity: _Activity,
    closing: _UpstreamClosing,
) -> int | None:
    """Returns the client's close code when the client closed; None when the upstream did."""
    rewrite = auth_key is not None
    try:
        while True:
            message = await client.receive()
            if message["type"] == "websocket.disconnect":
                return message.get("code") or 1000
            text = message.get("text")
            if text is not None:
                if rewrite:
                    assert auth_key is not None
                    text = rules.rewrite_auth_frame(text, auth_key)
                    rewrite = False
                await upstream.send(text)
            elif message.get("bytes") is not None:
                await upstream.send(message["bytes"])
            await activity.seen()
    except ConnectionClosed as exc:
        closing.error = exc
        return None


async def _upstream_to_client(
    client: WebSocket, upstream: ClientConnection, activity: _Activity, closing: _UpstreamClosing
) -> None:
    try:
        async for frame in upstream:
            if isinstance(frame, str):
                await client.send_text(frame)
            else:
                await client.send_bytes(frame)
            await activity.seen()
    except ConnectionClosed as exc:
        closing.error = exc
    except WebSocketDisconnect:
        pass  # the client is gone: its receive side reports how it closed


def _sendable(code: int | None, default: int) -> int:
    if code is not None and (code in _SENDABLE_CODES or 3000 <= code <= 4999):
        return code
    return default
