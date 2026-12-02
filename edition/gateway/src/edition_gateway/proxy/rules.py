"""What the workspace proxy forwards, strips and adds, and what the gateway answers itself.

A workspace belongs to the person using it, but the agent inside can be steered by what it
reads, and it controls everything the workspace sends back. So:

- nothing that identifies the person to the gateway (cookies, ``Authorization``, a session key)
  reaches a workspace, which gets its own credential instead;
- nothing a workspace sets on the browser (cookies, CORS grants) reaches it, except the editor's
  own ``openhands_editor_*`` cookies under ``/vscode``;
- files the agent wrote are served sandboxed, so their scripts cannot act as the person;
- forwarding headers are rebuilt from the request the gateway received, never trusted.
"""

import json
import re
from collections.abc import Iterable
from enum import Enum
from urllib.parse import unquote_plus

from starlette.requests import HTTPConnection


class Upstream(Enum):
    INGRESS = "ingress"  # the image's ingress, port 8000: Agent Server and automation
    EDITOR = "editor"  # VS Code (the code-server proxy), port 8001


SESSION_PLACEHOLDER = "edition-session"  # what Canvas sends as its session key; never forwarded
VSCODE_BASE_PATH = "/vscode"
EDITION_API_PREFIX = "/api/edition"
INTERNAL_PREFIXES = ("/llm", "/internal")  # the internal listener's; never served here
WORKSPACE_SESSION_PATH = "/api/auth/workspace-session"
EDITOR_COOKIE_PREFIX = "openhands_editor_"
# Agent Server sockets read this query parameter before the X-Session-API-Key header.
SESSION_KEY_PARAM = "session_api_key"

NO_ACTIVE_ORG = "No active organization"
WORKSPACE_STARTING = "Workspace is starting"
RETRY_AFTER_S = 3

# The gateway marks the 401s it produces itself ("sign in"); a 401 relayed from a workspace is
# flagged in the request scope by the proxy and keeps no such mark.
LOGIN_HEADER = "X-Edition-Auth"
LOGIN_VALUE = "login"
RELAYED_SCOPE_KEY = "edition.relayed"

_WORKSPACE_FILES = re.compile(r"^/api/conversations/[^/]+/workspace(/|$)")
SANDBOX_HEADERS = (
    ("content-security-policy", "sandbox"),
    ("x-content-type-options", "nosniff"),
    ("cross-origin-resource-policy", "same-origin"),
)
_SANDBOX_NAMES = frozenset(name for name, _ in SANDBOX_HEADERS)

HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)
# Request headers that carry the person's credentials, or that the proxy sets itself.
_NOT_FORWARDED = frozenset(
    {"host", "cookie", "authorization", "x-session-api-key", "forwarded", "expect"}
)
# Response headers the gateway's own server sets.
_SERVER_SET = frozenset({"date", "server"})


def is_internal_only(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in INTERNAL_PREFIXES)


def is_edition_api(path: str) -> bool:
    return path == EDITION_API_PREFIX or path.startswith(EDITION_API_PREFIX + "/")


def has_dot_segment(path: str) -> bool:
    """Whether a decoded request path has a ``.`` or ``..`` segment. Browsers never send one,
    and the upstream client would resolve it, so the workspace would see another path than the
    one the gateway checked."""
    return any(segment in (".", "..") for segment in path.split("/"))


def is_workspace_file(path: str) -> bool:
    """Whether ``path`` (decoded) is served from a conversation's workspace: agent-written."""
    return _WORKSPACE_FILES.match(path) is not None


def forwarded_headers(conn: HTTPConnection) -> list[tuple[str, str]]:
    """``X-Forwarded-Host``, ``-Proto`` and ``-For`` describing the request this gateway
    received. The client's own forwarding headers are dropped, never trusted."""
    scheme = {"ws": "http", "wss": "https"}.get(conn.url.scheme, conn.url.scheme)
    headers = [
        ("x-forwarded-host", conn.headers.get("host") or conn.url.netloc),
        ("x-forwarded-proto", scheme),
    ]
    if conn.client is not None:
        headers.append(("x-forwarded-for", conn.client.host))
    return headers


def request_headers(
    conn: HTTPConnection, upstream: Upstream, session_key: str | None
) -> list[tuple[str, str]]:
    """Headers for an HTTP request to the workspace: the client's, minus hop-by-hop, credential
    and forwarding headers; plus the workspace's own credential (the ingress: its session key;
    the editor: only its ``openhands_editor_*`` cookies) and this gateway's forwarding headers."""
    raw = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in conn.headers.raw]
    listed = _connection_tokens(value for name, value in raw if name.lower() == "connection")
    kept = [
        (name, value)
        for name, value in raw
        if not (
            name.lower() in HOP_BY_HOP
            or name.lower() in listed
            or name.lower() in _NOT_FORWARDED
            or name.lower().startswith("x-forwarded-")
        )
    ]
    return kept + _credential(conn, upstream, session_key) + forwarded_headers(conn)


def socket_headers(
    conn: HTTPConnection, upstream: Upstream, session_key: str | None
) -> list[tuple[str, str]]:
    """Extra headers for a WebSocket handshake with the workspace: its credential and this
    gateway's forwarding headers (the WebSocket client writes the handshake's own headers)."""
    return _credential(conn, upstream, session_key) + forwarded_headers(conn)


def _credential(
    conn: HTTPConnection, upstream: Upstream, session_key: str | None
) -> list[tuple[str, str]]:
    if upstream is Upstream.EDITOR:
        cookies = editor_cookies(conn.headers.getlist("cookie"))
        return [("cookie", cookies)] if cookies else []
    return [("x-session-api-key", session_key)] if session_key else []


def editor_cookies(cookie_headers: Iterable[str]) -> str | None:
    """Only the editor's own ``openhands_editor_*`` cookies, as one ``Cookie`` value."""
    pairs = []
    for header in cookie_headers:
        for pair in header.split(";"):
            name, sep, _ = pair.strip().partition("=")
            if sep and name.strip().startswith(EDITOR_COOKIE_PREFIX):
                pairs.append(pair.strip())
    return "; ".join(pairs) or None


def response_headers(
    raw: Iterable[tuple[bytes, bytes]], upstream: Upstream, path: str
) -> list[tuple[bytes, bytes]]:
    """Headers of a workspace answer as the browser gets them: no hop-by-hop headers, no
    cookies (but the editor's own), no CORS grants from the ingress, and the sandbox headers on
    agent-written files (``path`` is the decoded request path)."""
    decoded = [(name.decode("latin-1").lower(), value) for name, value in raw]
    listed = _connection_tokens(
        value.decode("latin-1") for name, value in decoded if name == "connection"
    )
    sandboxed = upstream is Upstream.INGRESS and is_workspace_file(path)
    kept = []
    for name, value in decoded:
        if name in HOP_BY_HOP or name in listed or name in _SERVER_SET:
            continue
        if name == "set-cookie":
            if upstream is Upstream.EDITOR and _cookie_name(value).startswith(EDITOR_COOKIE_PREFIX):
                kept.append((b"set-cookie", value))
            continue
        if upstream is Upstream.INGRESS and name.startswith("access-control-"):
            continue
        if sandboxed and name in _SANDBOX_NAMES:
            continue
        kept.append((name.encode("latin-1"), value))
    if sandboxed:
        kept += [(name.encode(), value.encode()) for name, value in SANDBOX_HEADERS]
    return kept


def upstream_query(query_string: bytes, upstream: Upstream) -> str:
    """The query string to send on: as received, without ``session_api_key`` for the ingress
    (its sockets would read it ahead of the key the gateway sets)."""
    query = query_string.decode("latin-1")
    if upstream is Upstream.EDITOR:
        return query
    return "&".join(
        part
        for part in query.split("&")
        if part and unquote_plus(part.partition("=")[0]) != SESSION_KEY_PARAM
    )


def rewrite_auth_frame(text: str, session_key: str) -> str:
    """Canvas's first frame on a socket, ``{"type": "auth", "session_api_key": ...}``, carrying
    the workspace's key instead; any other text unchanged."""
    try:
        frame = json.loads(text)
    except ValueError:
        return text
    if not isinstance(frame, dict) or frame.get("type") != "auth":
        return text
    return json.dumps({**frame, SESSION_KEY_PARAM: session_key}, separators=(",", ":"))


def _connection_tokens(values: Iterable[str]) -> set[str]:
    """Header names a ``Connection`` header lists: hop-by-hop for this one connection."""
    return {token.strip().lower() for value in values for token in value.split(",")} - {""}


def _cookie_name(set_cookie: bytes) -> str:
    return set_cookie.decode("latin-1").partition("=")[0].strip()
