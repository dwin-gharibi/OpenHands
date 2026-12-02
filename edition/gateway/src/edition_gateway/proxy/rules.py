"""What the workspace proxy forwards, strips and adds, and what the gateway answers itself.

A workspace belongs to the person using it, but the agent inside can be steered by what it
reads, and it controls everything the workspace sends back. So:

- nothing that identifies the person to the gateway (cookies, ``Authorization``, a session key)
  reaches a workspace, which gets its own credential instead;
- nothing a workspace sets on the browser (cookies, CORS grants, service-worker scopes, the
  gateway's sign-in mark) reaches it, except the editor's own ``openhands_editor_*`` cookies
  and service workers under ``/vscode``;
- every ingress answer is sandboxed: opened as a page, its scripts cannot act as the person.
  Canvas reads those answers with fetch, XHR, EventSource and WebSocket, where a response's
  Content-Security-Policy has no effect;
- code from the workspace that Canvas would run in this origin (extension bundles) and service
  worker scripts are refused;
- forwarding headers are rebuilt from the request the gateway received, never trusted.
"""

import json
import re
from collections.abc import Iterable
from enum import Enum
from urllib.parse import unquote, unquote_plus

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
EXTENSIONS_REFUSED = "Canvas extensions from the workspace cannot run in this deployment"
SERVICE_WORKERS_REFUSED = "Service workers from the workspace are not allowed"
RETRY_AFTER_S = 3

# The gateway marks the 401s it produces itself ("sign in"); a 401 relayed from a workspace is
# flagged in the request scope by the proxy and keeps no such mark, even one it sent itself.
LOGIN_HEADER = "X-Edition-Auth"
LOGIN_VALUE = "login"
RELAYED_SCOPE_KEY = "edition.relayed"

_WORKSPACE_FILES = re.compile(r"^/api/conversations/[^/]+/workspace(/|$)")
# The entrypoint of an installed Canvas extension, which Canvas imports as a module.
_EXTENSION_BUNDLE = re.compile(r"^/api/canvas-extensions/installed/[^/]+/bundle/?$")
SANDBOX_POLICY = "sandbox"
NOSNIFF = "nosniff"
SAME_ORIGIN = "same-origin"
NO_REFERRER = "no-referrer"
SERVICE_WORKER_ALLOWED = "service-worker-allowed"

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
# Response headers the gateway's own server sets, or only the gateway may set.
_SERVER_SET = frozenset({"date", "server", LOGIN_HEADER.lower()})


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
    """Why an ingress request is never forwarded, or None. Canvas imports an extension's bundle
    as a script in this origin, and the agent can write it; a service worker script would let a
    page control every path here, ``/login`` included. ``conn``'s path is decoded."""
    if upstream is not Upstream.INGRESS:
        return None
    if _EXTENSION_BUNDLE.match(conn.url.path):
        return EXTENSIONS_REFUSED
    if conn.headers.get("service-worker", "").strip().lower() == "script":
        return SERVICE_WORKERS_REFUSED
    return None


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
    path).

    From either upstream: no hop-by-hop headers, no sign-in mark, and cookies only the
    editor's own. From the ingress: no CORS grants and no service-worker scope, and every
    answer sandboxed (CSP ``sandbox``, ``nosniff``, CORP ``same-origin``); on agent-written
    files the sandbox replaces the workspace's own policy, elsewhere it is added to it. From the
    editor: a service-worker scope only within ``/vscode/``, and ``no-referrer`` (its URLs
    carry a token), as the official image's ingress serves it."""
    decoded = [(name.decode("latin-1").lower(), value) for name, value in raw]
    listed = _connection_tokens(
        value.decode("latin-1") for name, value in decoded if name == "connection"
    )
    ingress = upstream is Upstream.INGRESS
    own_policy_dropped = ingress and is_workspace_file(path)
    kept = []
    for name, value in decoded:
        if name in HOP_BY_HOP or name in listed or name in _SERVER_SET:
            continue
        if name == "set-cookie":
            if not ingress and _cookie_name(value).startswith(EDITOR_COOKIE_PREFIX):
                kept.append((b"set-cookie", value))
            continue
        if name == SERVICE_WORKER_ALLOWED:
            if not ingress and _within_editor(value):
                kept.append((name.encode(), value))
            continue
        if ingress and (
            name.startswith("access-control-")
            or name in ("x-content-type-options", "cross-origin-resource-policy")
            or (name == "content-security-policy" and own_policy_dropped)
        ):
            continue
        if not ingress and name == "referrer-policy":
            continue
        kept.append((name.encode("latin-1"), value))
    if ingress:
        kept += [
            (b"content-security-policy", SANDBOX_POLICY.encode()),
            (b"x-content-type-options", NOSNIFF.encode()),
            (b"cross-origin-resource-policy", SAME_ORIGIN.encode()),
        ]
    else:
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


def _within_editor(service_worker_allowed: bytes) -> bool:
    """Whether a ``Service-Worker-Allowed`` scope stays under ``/vscode/``, read as the browser
    resolves it: percent-decoded, with dot segments, query and fragment."""
    scope = unquote(service_worker_allowed.decode("latin-1").strip())
    scope = scope.partition("#")[0].partition("?")[0]
    return (
        scope.startswith(VSCODE_BASE_PATH + "/")
        and "\\" not in scope
        and not has_dot_segment(scope)
    )
