"""What the workspace proxy forwards, strips and adds, and what the gateway answers itself.

A workspace belongs to the person using it, but the agent inside can be steered by what it
reads, and it controls everything the workspace sends back. So:

- **Requests to a workspace:** they carry nothing that identifies the person to the gateway
  (cookies, ``Authorization``, a session key): the ingress gets the workspace's own key, the
  editor only its own ``openhands_editor_*`` cookies. Hop-by-hop and forwarding headers are
  dropped, and forwarding headers are rebuilt from the request the gateway received.
- **Answered by the gateway itself, never forwarded:** the Canvas extension API (an empty
  listing, else 403: Canvas would run an extension's code in this origin, and the agent can
  write it); and a request for a service worker script (``Service-Worker: script``, 403) to the
  ingress, or to exactly ``/vscode``, whose default scope would be ``/``.
- **Answers relayed to the browser:**
  - From either upstream: no hop-by-hop header, nor any header that changes the browser's
    state for the whole site or reports on it (``_NEVER_RELAYED``: the gateway's own sign-in
    mark, ``Clear-Site-Data``, ``Strict-Transport-Security``, ``Refresh``, ``Link``,
    ``Alt-Svc``, ``NEL``, ``Report-To``, ``Reporting-Endpoints``, CSP report-only,
    ``Accept-CH``, ``Critical-CH``, ``Set-Login``). The workspace's ``Cache-Control``,
    ``Expires`` and ``Service-Worker-Allowed`` are dropped too, and every answer gets
    ``Cache-Control: private, no-store``: what a person's workspace says is kept by no cache.
  - From the ingress: no cookies and no CORS grants, and every answer sandboxed: CSP
    ``sandbox`` (replacing the workspace's own policy on workspace files, added beside it
    elsewhere), ``nosniff`` and CORP ``same-origin``. Canvas reads those answers with fetch,
    XHR, EventSource and WebSocket, where a response's CSP has no effect. A workspace file whose
    relayed ``Content-Type`` is exactly ``application/pdf`` gets no CSP, leaving it to the
    browser's built-in PDF viewer, as Canvas's preview expects: ``nosniff`` keeps the browser
    from reading it as anything else, and a PDF's own scripts run in the viewer, not in this
    origin.
  - From the editor: only its own cookies; ``Service-Worker-Allowed: /vscode/`` on every answer,
    so no worker script it serves can control a page outside ``/vscode/``; and
    ``Referrer-Policy: no-referrer`` (its URLs carry a token).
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
WORKSPACE_NOT_ANSWERING = "The workspace is not answering"
EXTENSIONS_REFUSED = "Canvas extensions from the workspace cannot run in this deployment"
SERVICE_WORKERS_REFUSED = "Service workers from the workspace are not allowed"
RETRY_AFTER_S = 3

# The gateway marks the 401s it produces itself ("sign in"); a 401 relayed from a workspace is
# flagged in the request scope by the proxy and keeps no such mark, even one it sent itself.
LOGIN_HEADER = "X-Edition-Auth"
LOGIN_VALUE = "login"
RELAYED_SCOPE_KEY = "edition.relayed"

_WORKSPACE_FILES = re.compile(r"^/api/conversations/[^/]+/workspace(/|$)")
EXTENSIONS_API = "/api/canvas-extensions"
EXTENSIONS_LISTING = EXTENSIONS_API + "/installed"
EMPTY_EXTENSIONS_LISTING = {"canvas_extensions": []}  # what the Agent Server's listing returns
SANDBOX_POLICY = "sandbox"
NOSNIFF = "nosniff"
SAME_ORIGIN = "same-origin"
NO_REFERRER = "no-referrer"
SERVICE_WORKER_ALLOWED = "service-worker-allowed"
EDITOR_WORKER_SCOPE = VSCODE_BASE_PATH + "/"
NO_STORE = "private, no-store"
PDF = "application/pdf"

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
# Response headers never relayed from a workspace: set by the gateway's own server, or only by
# the gateway; changing the browser's state for the whole site, or reporting on it; or decided
# by the gateway (caching: every relayed answer gets NO_STORE; service-worker scope).
_NEVER_RELAYED = frozenset(
    {
        "date",
        "server",
        LOGIN_HEADER.lower(),
        "clear-site-data",
        "strict-transport-security",
        "refresh",
        "link",
        "alt-svc",
        "nel",
        "report-to",
        "reporting-endpoints",
        "content-security-policy-report-only",
        "accept-ch",
        "critical-ch",
        "set-login",
        "cache-control",
        "expires",
        SERVICE_WORKER_ALLOWED,
    }
)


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


def refusal(conn: HTTPConnection, upstream: Upstream) -> str | None:
    """Why a request is refused outright, or None: a service worker script from the ingress, or
    at exactly ``/vscode`` (whose default scope is ``/``), would let a page control every path
    here, ``/login`` included. The editor's own workers live under ``/vscode/``."""
    if conn.headers.get("service-worker", "").strip().lower() != "script":
        return None
    if upstream is Upstream.INGRESS or conn.url.path == VSCODE_BASE_PATH:
        return SERVICE_WORKERS_REFUSED
    return None


def _canonical(path: str) -> str:
    """A decoded path as the extension rules compare it: repeated slashes collapsed, any case."""
    return re.sub(r"/{2,}", "/", path).lower()


def is_extensions_api(path: str) -> bool:
    """Whether a decoded path is in the Canvas extension API, however it is spelled. Canvas
    builds those paths from extension names the workspace lists, so a name can make them
    anything under it: the gateway answers the whole subtree."""
    canonical = _canonical(path)
    return canonical == EXTENSIONS_API or canonical.startswith(EXTENSIONS_API + "/")


def is_extensions_listing(path: str) -> bool:
    """Whether a decoded path is the listing of installed extensions, which Canvas polls."""
    return _canonical(path) == EXTENSIONS_LISTING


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
    """Headers of a workspace answer as the browser gets them (``path`` is the decoded request
    path); the module docstring says which and why."""
    decoded = [(name.decode("latin-1").lower(), value) for name, value in raw]
    listed = _connection_tokens(
        value.decode("latin-1") for name, value in decoded if name == "connection"
    )
    ingress = upstream is Upstream.INGRESS
    workspace_file = ingress and is_workspace_file(path)
    kept = []
    for name, value in decoded:
        if name in HOP_BY_HOP or name in listed or name in _NEVER_RELAYED:
            continue
        if name == "set-cookie":
            if not ingress and _cookie_name(value).startswith(EDITOR_COOKIE_PREFIX):
                kept.append((b"set-cookie", value))
            continue
        if ingress and (
            name.startswith("access-control-")
            or name in ("x-content-type-options", "cross-origin-resource-policy")
            or (name == "content-security-policy" and workspace_file)
        ):
            continue
        if not ingress and name == "referrer-policy":
            continue
        kept.append((name.encode("latin-1"), value))
    # Exactly one Content-Type as relayed, exactly the PDF type: the browser cannot read it as a
    # page.
    content_types = [value.strip().lower() for name, value in kept if name == b"content-type"]
    previewable_pdf = workspace_file and content_types == [PDF.encode()]
    kept.append((b"cache-control", NO_STORE.encode()))
    if ingress:
        if not previewable_pdf:
            kept.append((b"content-security-policy", SANDBOX_POLICY.encode()))
        kept += [
            (b"x-content-type-options", NOSNIFF.encode()),
            (b"cross-origin-resource-policy", SAME_ORIGIN.encode()),
        ]
    else:
        # On every editor answer, and never derived from the editor's own value (parsers
        # disagree on encoded '?', '#' and tabs around dot segments): a script it serves where
        # the default scope is wider, such as exactly /vscode, still controls nothing outside.
        kept.append((SERVICE_WORKER_ALLOWED.encode(), EDITOR_WORKER_SCOPE.encode()))
        kept.append((b"referrer-policy", NO_REFERRER.encode()))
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
