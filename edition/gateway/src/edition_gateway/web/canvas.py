"""Canvas, served by the gateway, which Canvas then uses as its "local" backend.

``serve`` handles whatever no route matched. Files of the Canvas build (``settings.canvas_dir``)
are served as they are, to anyone, except dotfiles: the hashed ``/assets/*`` are cached for
good, everything else is revalidated. Any other GET (or HEAD) is a page load:

- not signed in: a redirect to the sign-in page, which brings the person back;
- no active org: a page saying so, with a sign-out link; no workspace is started;
- the workspace not running: the starting page, which polls until it runs. A GET starts it
  (not within the cool-down after a failed start: the page shows the failure and a retry);
- the workspace running but not answering the proxy: the starting page, which says so and whose
  retry restarts it;
- otherwise ``index.html``, with the runtime flags Canvas reads injected before its first script.
"""

import json
import re
import secrets
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from starlette.types import Receive, Scope, Send
from starlette.websockets import WebSocketClose

from ..api.common import PREFIX
from ..proxy import rules
from ..proxy.http_proxy import is_running
from ..proxy.routes import caller
from ..rbac.identity import UserSuspendedError
from ..settings import EditionSettings
from ..workspaces.manager import WorkspaceState
from .pages import LOGIN_PATH, render

INDEX = "index.html"
ASSETS_PREFIX = "/assets/"
CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
CACHE_REVALIDATE = "no-cache"
# A missing file with one of these extensions is a 404, not a page load (as the official
# image's static server decides, scripts/static-server.mjs).
ASSET_EXTENSIONS = frozenset(
    {
        ".br",
        ".css",
        ".gif",
        ".gz",
        ".html",
        ".htm",
        ".ico",
        ".jpeg",
        ".jpg",
        ".js",
        ".json",
        ".map",
        ".mjs",
        ".mp3",
        ".png",
        ".svg",
        ".ttf",
        ".txt",
        ".wav",
        ".webmanifest",
        ".webp",
        ".woff",
        ".woff2",
        ".xml",
    }
)
# The onboarding and consent choices, as tests/e2e/mock-llm/utils/mock-llm-helpers.ts sets them,
# written only where the browser has none: the org runs the LLM setup, and nothing is tracked.
LOCAL_STORAGE_DEFAULTS = {
    "analytics-consent": "false",
    "openhands-telemetry-consent": "denied",
    "openhands-telemetry-first-use": "true",
    "openhands-onboarded": "1",
}
STARTING_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-{nonce}'; "
    "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)
_FIRST_SCRIPT = re.compile(r"<script\b", re.IGNORECASE)
_HEAD_END = re.compile(r"</head\s*>", re.IGNORECASE)


async def serve(scope: Scope, receive: Receive, send: Send) -> None:
    """The public app's fallback for everything no route matched (``router.default``)."""
    if scope["type"] == "websocket":
        await WebSocketClose()(scope, receive, send)
        return
    request = Request(scope, receive)
    response = await _respond(request)
    await response(scope, receive, send)


async def _respond(request: Request) -> Response:
    path = request.url.path
    if request.method not in ("GET", "HEAD") or rules.is_internal_only(path):
        raise HTTPException(404)
    if any(segment.startswith(".") for segment in path.split("/")):
        raise HTTPException(404)  # never a dotfile of the build, nor a page load
    if path in ("/", f"/{INDEX}"):
        return await page_load(request)
    canvas_dir = request.app.state.gateway.settings.canvas_dir
    found = _build_file(canvas_dir, path) if canvas_dir is not None else None
    if found is not None:
        cache = CACHE_IMMUTABLE if path.startswith(ASSETS_PREFIX) else CACHE_REVALIDATE
        return FileResponse(
            found, headers={"Cache-Control": cache, "X-Content-Type-Options": "nosniff"}
        )
    if PurePosixPath(path).suffix.lower() in ASSET_EXTENSIONS:
        raise HTTPException(404)
    return await page_load(request)


async def page_load(request: Request) -> Response:
    try:
        identity = await caller(request)
    except UserSuspendedError:
        identity = None  # signed out, as far as pages go: the sign-in page explains
    if identity is None:
        return RedirectResponse(_sign_in_url(request), status_code=302)
    if identity.org is None:
        return render("no_org.html", 403)
    gateway = request.app.state.gateway
    # A HEAD (a link checker, a prefetch) only looks: it never starts the workspace.
    ws, state = await gateway.proxy.own_workspace(identity, start=request.method == "GET")
    if not is_running(state):
        return starting_page(state)
    if await gateway.proxy.still_not_answering(ws.id, state):
        return starting_page(state, rules.WORKSPACE_NOT_ANSWERING)
    return canvas_index(gateway.settings)


def starting_page(state: WorkspaceState | None, error: str | None = None) -> HTMLResponse:
    """Polls the workspace status every 2 s and reloads once it runs and answers; shows a
    failed start, or a running workspace that does not answer, with a way to try again."""
    nonce = secrets.token_urlsafe(16)
    if error is None and state is not None and state.status == "error":
        error = state.error
    response = render(
        "starting.html",
        nonce=nonce,
        status=state.status if state is not None else "stopped",
        error=error,
        status_url=f"{PREFIX}/workspace/status",
        start_url=f"{PREFIX}/workspace/start",
        restart_url=f"{PREFIX}/workspace/restart",
    )
    response.headers["Content-Security-Policy"] = STARTING_CSP.format(nonce=nonce)
    return response


def canvas_index(settings: EditionSettings) -> Response:
    index = settings.canvas_dir / INDEX if settings.canvas_dir is not None else None
    if index is None or not index.is_file():
        return HTMLResponse(
            "<p>The Canvas build is not installed (EDITION_CANVAS_DIR).</p>",
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )
    html = inject(index.read_text(encoding="utf-8"), runtime_script(settings))
    return HTMLResponse(
        html, headers={"Cache-Control": "no-store", "X-Frame-Options": "SAMEORIGIN"}
    )


def runtime_script(settings: EditionSettings) -> str:
    """The flags Canvas reads at start: served by an edition gateway, the placeholder session
    key, the editor's path on this origin (only with the editor enabled: without it Canvas
    hides its editor control and never asks for it), do-not-track; and the onboarding and
    consent choices. Never the lock-to-cloud or auth-required flags."""
    parts = [
        "window.__AGENT_CANVAS_EDITION__=true;",
        f"window.__AGENT_CANVAS_SESSION_API_KEY__={_js(rules.SESSION_PLACEHOLDER)};",
    ]
    if settings.editor_enabled:
        parts.append(f"window.__AGENT_CANVAS_VSCODE_BASE_PATH__={_js(rules.VSCODE_BASE_PATH)};")
    if settings.do_not_track:
        parts.append("window.__AGENT_CANVAS_DO_NOT_TRACK__=true;")
    parts.append(
        f"try{{var s=window.localStorage,d={_js(LOCAL_STORAGE_DEFAULTS)};"
        "for(var k in d){if(s.getItem(k)===null){s.setItem(k,d[k]);}}}catch(e){}"
    )
    return "<script>(function(){" + "".join(parts) + "}());</script>"


def inject(html: str, script: str) -> str:
    """``script`` before the page's first script, so it runs before any of Canvas's code."""
    anchor = _FIRST_SCRIPT.search(html) or _HEAD_END.search(html)
    if anchor is None:
        return script + html
    return html[: anchor.start()] + script + html[anchor.start() :]


def _js(value: object) -> str:
    """A JavaScript literal that cannot end the inline script it sits in."""
    return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e")


def _sign_in_url(request: Request) -> str:
    raw_path = request.scope.get("raw_path") or quote(request.url.path).encode("ascii")
    query = request.scope.get("query_string", b"")
    back = raw_path.decode("latin-1") + (f"?{query.decode('latin-1')}" if query else "")
    return f"{LOGIN_PATH}?returnTo={quote(back, safe='')}"


def _build_file(canvas_dir: Path, path: str) -> Path | None:
    """The file of the Canvas build at ``path`` (decoded), if there is one inside it."""
    relative = path.lstrip("/")
    segments = relative.split("/")
    if any(s in ("", ".", "..") for s in segments) or "\\" in relative or "\x00" in relative:
        return None
    root = canvas_dir.resolve()
    try:
        candidate = (root / relative).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate
