"""The workspace proxy, Canvas serving, workspace readiness and the internal webhooks.

The gateway serves its public app on a real port; each person's workspace is a pair of real-port
stand-ins (tests/servers.py) that record what reaches them. Alice and Bob share the org Acme and
each has their own workspace; Carol belongs to no org.
"""

import asyncio
import json
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select, update
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from edition_gateway.__main__ import SERVER_OPTIONS
from edition_gateway.app import GatewayState
from edition_gateway.db.models import Conversation, Session, User, Workspace
from edition_gateway.identity import clock
from edition_gateway.identity.api_keys import ApiKeyService
from edition_gateway.identity.orgs import OrgService
from edition_gateway.identity.sessions import SessionService
from edition_gateway.identity.users import UserService
from edition_gateway.proxy.rules import WORKSPACE_NOT_ANSWERING
from edition_gateway.workspaces import keys
from edition_gateway.workspaces.manager import START_FAILED
from servers import (
    EDITOR_COOKIE,
    LOOPBACK,
    SSE_EVENTS,
    SSE_GAP_S,
    FakeEditorServer,
    FakeIngressServer,
    PortDriver,
    RealServer,
    bind_loopback,
)

V1 = "/api/edition/v1"
PLACEHOLDER = "edition-session"
EVIL = "http://evil.example"
ASSET = "/assets/app-1a2b.js"
CANVAS_INDEX = (
    '<!doctype html><html><head><meta charset="utf-8"><title>OpenHands</title>'
    f'<link rel="modulepreload" href="{ASSET}">'
    "<script>document.documentElement.dataset.theme='dark'</script>"
    '</head><body><div id="root"></div>'
    f'<script type="module" src="{ASSET}"></script></body></html>'
)


@dataclass
class Person:
    user: User
    token: str

    @property
    def cookie(self) -> dict[str, str]:
        return {"Cookie": f"openhands_auth={self.token}"}

    def canvas(self, origin: str, **extra: str) -> dict[str, str]:
        """What Canvas sends: the session cookie, the browser's Origin, the placeholder key."""
        return {**self.cookie, "Origin": origin, "X-Session-API-Key": PLACEHOLDER, **extra}


# --- fixtures --------------------------------------------------------------------------------


@pytest.fixture
def gateway_socket():
    sock = bind_loopback()
    yield sock
    sock.close()


@pytest.fixture
def origin(gateway_socket) -> str:
    return f"http://{LOOPBACK}:{gateway_socket.getsockname()[1]}"


@pytest.fixture
def canvas_dir(tmp_path) -> Path:
    root = tmp_path / "canvas"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(CANVAS_INDEX)
    (root / ASSET.lstrip("/")).write_text("console.log('canvas');")
    (root / "favicon.ico").write_bytes(b"\x00\x00\x01\x00")
    return root


@pytest.fixture
def editor_enabled() -> bool:
    """The browser editor is off, as by default, unless a test turns it on (``EDITOR_ON``)."""
    return False


EDITOR_ON = pytest.mark.parametrize("editor_enabled", [True])


@pytest.fixture
def settings(settings, origin, canvas_dir, editor_enabled):
    """The public URL is the gateway's real port, so the browser's Origin is an allowed one."""
    return settings.model_copy(
        update={
            "public_url": origin,
            "allowed_origins": [origin],
            "canvas_dir": canvas_dir,
            "editor_enabled": editor_enabled,
        }
    )


@pytest.fixture
async def ingress_a():
    async with FakeIngressServer("ingress-a") as server:
        yield server


@pytest.fixture
async def ingress_b():
    async with FakeIngressServer("ingress-b") as server:
        yield server


@pytest.fixture
async def editor():
    async with FakeEditorServer("editor") as server:
        yield server


@pytest.fixture
def driver() -> PortDriver:
    return PortDriver()


@pytest.fixture
def gateway(settings, driver) -> GatewayState:
    # No ingress transport: the manager and the proxy make real HTTP calls to the stand-ins.
    state = GatewayState(settings, driver=driver)
    state.workspaces.poll_interval_s = 0.01
    return state


@pytest.fixture
async def server(public_app, gateway_socket):
    """The public app on its port, with the server options the gateway runs with."""
    async with RealServer(public_app, gateway_socket, **SERVER_OPTIONS) as running_server:
        yield running_server


@pytest.fixture
async def http(server):
    async with httpx.AsyncClient(base_url=server.url, trust_env=False) as client:
        yield client


@pytest.fixture
async def people(db, settings, driver, ingress_a, ingress_b, editor):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    org = await orgs.create("Acme", alice)
    bob = await users.create("bob@x.com")
    await orgs.add_member(org, bob, "member")
    carol = await users.create("carol@x.com")
    sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
    found = SimpleNamespace(org=org)
    for name, user, active in (("alice", alice, org), ("bob", bob, org), ("carol", carol, None)):
        _, raw = await sessions.create(user, active.id if active else None, "pytest")
        setattr(found, name, Person(user, raw))
    await db.commit()
    driver.route(alice.id, ingress_a, editor)
    driver.route(bob.id, ingress_b, editor)
    return found


# --- helpers ---------------------------------------------------------------------------------


async def running(gateway: GatewayState, person: Person, org) -> Workspace:
    ws = await gateway.workspaces.get_or_create(person.user, org)
    await gateway.workspaces.ensure_running(ws.id)
    return ws


def session_key(gateway: GatewayState, ws: Workspace) -> str:
    return keys.session_key(gateway.crypto, ws)


async def until(condition, timeout_s: float = 5.0) -> None:
    for _ in range(int(timeout_s / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not met in time")


async def status_until(
    http, person: Person, wanted: str, timeout_s: float = 5.0, *, clear: bool = False
) -> dict:
    """The status once it is ``wanted`` (and, with ``clear``, reports no error)."""
    for _ in range(int(timeout_s / 0.02)):
        body = (await http.get(f"{V1}/workspace/status", headers=person.cookie)).json()
        if body["status"] == wanted and not (clear and body["error"]):
            return body
        await asyncio.sleep(0.02)
    raise AssertionError(f"the workspace never became {wanted}")


async def workspace_row(gateway: GatewayState, ws_id: str) -> Workspace:
    async with gateway.db() as db:
        return await db.get(Workspace, ws_id)


async def workspaces_of(gateway: GatewayState, user: User) -> list[Workspace]:
    async with gateway.db() as db:
        return list(
            (await db.execute(select(Workspace).where(Workspace.user_id == user.id))).scalars()
        )


def ws_connect(server, path: str, person: Person | None, origin: str | None, **headers: str):
    """A browser-like socket client: no frame size limit of its own."""
    extra = {**(person.cookie if person else {}), **headers}
    return connect(
        server.ws_url + path,
        additional_headers=extra,
        origin=origin,
        proxy=None,
        open_timeout=5,
        max_size=None,
    )


async def handshake_refusal(server, path: str, person: Person | None, origin: str | None):
    """The HTTP answer that refused a WebSocket handshake."""
    with pytest.raises(InvalidStatus) as refused:
        async with ws_connect(server, path, person, origin):
            pass
    return refused.value.response


def nowhere() -> str:
    """A base URL where nothing listens: a workspace upstream that does not answer."""
    sock = bind_loopback()
    url = f"http://{LOOPBACK}:{sock.getsockname()[1]}"
    sock.close()
    return url


def starting_message(page: str) -> str:
    """What the starting page says about the workspace."""
    found = re.search(r'<p id="starting-state"[^>]*>(.*?)</p>', page, re.DOTALL)
    assert found is not None
    return found.group(1)


def hold_starts(driver: PortDriver) -> asyncio.Event:
    """Workspace starts wait inside the driver until the returned event is set."""
    release = asyncio.Event()

    async def hold() -> None:
        await release.wait()

    driver.start_hook = hold
    return release


NODE_RUN_SCRIPT = """
const [script, before] = process.argv.slice(-2);
const store = new Map(Object.entries(JSON.parse(before)));
globalThis.window = {
  localStorage: {
    getItem: (key) => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => store.set(key, String(value)),
  },
};
new Function(script)();
const { localStorage, ...globals } = window;
console.log(JSON.stringify({ globals, storage: Object.fromEntries(store) }));
"""


def run_in_page(script: str, storage: dict[str, str]) -> dict:
    """Run an inline page script against a window with ``storage`` as its localStorage."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is needed to run the injected page script")
    done = subprocess.run(
        [node, "-e", NODE_RUN_SCRIPT, script, json.dumps(storage)],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(done.stdout)


# --- HTTP proxy ------------------------------------------------------------------------------


async def test_http_proxy_swaps_credentials_and_sets_forwarded_headers(
    http, gateway, people, origin, ingress_a
):
    ws = await running(gateway, people.alice, people.org)

    r = await http.post(
        "/api/echo/items?x=1",
        content=b'{"name":"n"}',
        headers=people.alice.canvas(
            origin,
            **{
                "Content-Type": "application/json",
                "Authorization": "Basic Zm9vOmJhcg==",
                "X-Forwarded-For": "6.6.6.6",
                "X-Forwarded-Host": "evil.example",
                "X-Forwarded-Proto": "https",
                "Forwarded": "for=6.6.6.6;host=evil.example",
                "Connection": "keep-alive, X-Hop",
                "X-Hop": "1",
                "X-Kept": "yes",
            },
        ),
    )

    assert r.status_code == 200
    assert r.json()["body"] == '{"name":"n"}'
    seen = ingress_a.seen("/api/echo/items")[-1]
    assert (seen.method, seen.query) == ("POST", "x=1")
    assert seen.headers_named("x-session-api-key") == [session_key(gateway, ws)]
    for dropped in ("cookie", "authorization", "forwarded", "x-hop"):
        assert seen.header(dropped) is None
    assert seen.headers_named("x-forwarded-for") == [LOOPBACK]
    assert seen.headers_named("x-forwarded-host") == [origin.removeprefix("http://")]
    assert seen.headers_named("x-forwarded-proto") == ["http"]
    assert seen.header("x-kept") == "yes"


async def test_server_info_alive_health_ready_proxied(http, gateway, people, ingress_a):
    ws = await running(gateway, people.alice, people.org)

    for path in ("/server_info", "/alive", "/health", "/ready"):
        r = await http.get(path, headers=people.alice.cookie)

        assert r.status_code == 200
        assert r.json() == {"server": "ingress-a", "path": path}
        assert ingress_a.seen(path)[-1].header("x-session-api-key") == session_key(gateway, ws)


async def test_sse_streams_incrementally(http, gateway, people):
    await running(gateway, people.alice, people.org)
    loop = asyncio.get_running_loop()
    arrivals: list[tuple[float, bytes]] = []

    async with http.stream("GET", "/api/stream", headers=people.alice.cookie) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        assert r.headers.get_list("cache-control") == ["private, no-store"]
        async for chunk in r.aiter_raw():
            arrivals.append((loop.time(), chunk))

    assert b"".join(chunk for _, chunk in arrivals) == b"".join(
        f"data: {n}\n\n".encode() for n in range(SSE_EVENTS)
    )
    # Each event came through when the upstream sent it, not all together at the end.
    assert arrivals[-1][0] - arrivals[0][0] >= (SSE_EVENTS - 1) * SSE_GAP_S * 0.8


@EDITOR_ON
async def test_proxy_cookie_write_requires_csrf(
    http, db, gateway, people, origin, ingress_a, editor
):
    await running(gateway, people.alice, people.org)
    _, api_key = await ApiKeyService(db).create(people.alice.user, "cli")
    await db.commit()
    cookie = people.alice.cookie

    api = [
        await http.post("/api/echo/w", headers={**cookie, "Origin": origin}),
        await http.post("/api/echo/w", headers=people.alice.canvas(EVIL)),
        await http.post("/api/echo/w", headers=people.alice.canvas(origin)),
        await http.post("/api/echo/w", headers={"Authorization": f"Bearer {api_key}"}),
    ]
    editor_writes = [
        await http.post("/vscode/w", headers=cookie),
        await http.post("/vscode/w", headers={**cookie, "Origin": EVIL}),
        await http.post("/vscode/w", headers={**cookie, "Origin": origin}),
        await http.post("/vscode/w", headers={**cookie, "Referer": f"{origin}/vscode/"}),
    ]

    # The API needs an allowed Origin and a marker header; the editor sends no marker, so an
    # allowed Origin (or Referer) is enough there. An API key needs neither.
    assert [r.status_code for r in api] == [403, 403, 200, 200]
    assert [r.status_code for r in editor_writes] == [403, 403, 200, 200]
    assert len(ingress_a.seen("/api/echo/w")) == 2
    assert len(editor.seen("/vscode/w")) == 2


async def test_ingress_set_cookie_dropped(http, gateway, people, ingress_a):
    await running(gateway, people.alice, people.org)
    async with httpx.AsyncClient(trust_env=False) as direct:
        assert (await direct.get(f"{ingress_a.url}/alive")).headers.get_list("set-cookie")

    for path in ("/api/echo/c", "/server_info", "/alive", "/health", "/ready"):
        r = await http.get(path, headers=people.alice.cookie)

        assert r.status_code == 200
        assert r.headers.get_list("set-cookie") == []
    # Nor does the gateway keep them: no later request carries one back to a workspace.
    proxied = [seen for seen in ingress_a.requests if seen.header("x-forwarded-host")]
    assert len(proxied) == 5
    assert [seen.header("cookie") for seen in proxied] == [None] * 5


async def test_workspace_manager_keeps_no_cookies(gateway, people, ingress_a, ingress_b):
    # Every answer from Alice's workspace sets cookies; all workspaces share 127.0.0.1 here.
    await running(gateway, people.alice, people.org)
    await running(gateway, people.bob, people.org)

    started_bob = ingress_b.requests
    assert started_bob  # readiness and LLM setup calls
    assert [seen.header("cookie") for seen in started_bob] == [None] * len(started_bob)


async def test_workspace_session_route_answered_locally(http, gateway, people, origin, ingress_a):
    await running(gateway, people.alice, people.org)

    r = await http.post("/api/auth/workspace-session", headers=people.alice.canvas(origin))

    assert r.status_code == 204
    assert r.headers.get_list("set-cookie") == []
    assert ingress_a.seen("/api/auth/workspace-session") == []


async def test_workspace_files_sandboxed(http, gateway, people, origin, ingress_a):
    await running(gateway, people.alice, people.org)
    files = f"/api/conversations/{uuid.uuid4()}/workspace"

    for path in (f"{files}/index.html", files, f"{files[:-1]}%65/page.html"):
        r = await http.get(path, headers=people.alice.cookie)

        assert r.status_code == 200
        assert r.headers.get_list("content-security-policy") == ["sandbox"]
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["cross-origin-resource-policy"] == "same-origin"
        assert "access-control-allow-origin" not in r.headers
        assert "access-control-allow-credentials" not in r.headers
    # A dot segment would let the workspace see another path than the one checked here.
    dotted = await http.get(f"/api/echo/%2e%2e{files}/x.html", headers=people.alice.cookie)
    assert dotted.status_code == 400
    assert not [seen for seen in ingress_a.requests if seen.path.startswith("/api/echo")]
    # Scripts that did run there would have an opaque origin: the edition API refuses them.
    stolen = await http.post(
        f"{V1}/api-keys",
        json={"name": "stolen"},
        headers={**people.alice.cookie, "Origin": "null", "X-Requested-With": "x"},
    )
    assert stolen.status_code == 403


async def test_workspace_pdfs_previewable_html_sandboxed(http, gateway, people):
    await running(gateway, people.alice, people.org)
    files = f"/api/conversations/{uuid.uuid4()}/workspace"

    pdf = await http.get(f"{files}/report.pdf", headers=people.alice.cookie)
    html = await http.get(f"{files}/index.html", headers=people.alice.cookie)
    pdf_or_html = await http.get(
        f"{files}/report.pdf", params={"also": "text/html"}, headers=people.alice.cookie
    )
    pdf_elsewhere = await http.get(
        "/api/respond", params={"type": "application/pdf"}, headers=people.alice.cookie
    )
    pdf_type_not_relayed = await http.get(
        f"{files}/report.pdf", params={"connection": "content-type"}, headers=people.alice.cookie
    )

    # Canvas previews PDFs in the browser's own viewer; nosniff keeps them PDFs.
    assert (pdf.status_code, pdf.headers["content-type"]) == (200, "application/pdf")
    assert "content-security-policy" not in pdf.headers
    assert pdf.headers["x-content-type-options"] == "nosniff"
    for page in (html, pdf_or_html, pdf_elsewhere, pdf_type_not_relayed):
        assert page.headers.get_list("content-security-policy") == ["sandbox"]


@EDITOR_ON
async def test_relayed_answers_never_set_browser_state(http, gateway, people):
    await running(gateway, people.alice, people.org)
    set_by_upstream = {
        "Clear-Site-Data": '"*"',
        "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
        "Refresh": "0; url=http://evil.example/",
        "Link": "<http://evil.example/x.js>; rel=preload; as=script",
        "Alt-Svc": 'h3=":443"',
        "NEL": '{"report_to": "x", "max_age": 86400}',
        "Report-To": '{"group": "x", "max_age": 86400}',
        "Reporting-Endpoints": 'x="http://evil.example/reports"',
        "Content-Security-Policy-Report-Only": "default-src 'none'; report-uri /x",
        "Accept-CH": "Sec-CH-UA-Model",
        "Critical-CH": "Sec-CH-UA-Model",
        "Set-Login": "logged-in",
        "Expires": "Thu, 01 Jan 2099 00:00:00 GMT",
    }
    asked = [("header", f"{name}: {value}") for name, value in set_by_upstream.items()]
    asked.append(("header", "Cache-Control: public, max-age=31536000"))

    answers = [
        await http.get(path, params=asked, headers=people.alice.cookie)
        for path in ("/api/respond", "/vscode/respond")
    ]

    for answer in answers:
        assert answer.status_code == 200
        assert [name for name in set_by_upstream if name in answer.headers] == []
        # Nothing a person's workspace answers is kept by a cache.
        assert answer.headers.get_list("cache-control") == ["private, no-store"]


async def test_every_ingress_answer_sandboxed(http, gateway, people):
    await running(gateway, people.alice, people.org)
    page = [
        ("type", "text/html"),
        ("body", "<script>fetch('/api/edition/v1/api-keys', {method: 'POST'})</script>"),
        ("header", "Content-Security-Policy: default-src 'self'"),
    ]

    html = await http.get("/api/respond", params=page, headers=people.alice.cookie)
    info = await http.get("/server_info", headers=people.alice.cookie)

    # Opened as a page, no answer from the workspace may run script as the person. Outside the
    # workspace files, the workspace's own policy is kept alongside the sandbox.
    assert html.headers.get_list("content-security-policy") == ["default-src 'self'", "sandbox"]
    assert info.headers.get_list("content-security-policy") == ["sandbox"]
    for answer in (html, info):
        assert answer.headers["x-content-type-options"] == "nosniff"
        assert answer.headers["cross-origin-resource-policy"] == "same-origin"


async def test_extension_api_answered_by_gateway(http, gateway, people, origin, ingress_a):
    await running(gateway, people.alice, people.org)
    base = "/api/canvas-extensions"
    # Bundle URLs Canvas would build (encodeURIComponent, then URL resolution) for names a
    # workspace's own listing could return: "demo", "a/b", "..", "." and "".
    from_names = [
        f"{base}/installed/demo/bundle",
        f"{base}/installed/a%2Fb/bundle",
        f"{base}/bundle",
        f"{base}/installed/bundle",
        f"{base}/installed//bundle",
    ]
    other_spellings = [
        "/api//canvas-extensions/installed/demo/bundle",
        "/api%2Fcanvas-extensions/installed/demo/bundle",
        "/api/Canvas-Extensions/installed/demo/bundle",
        f"{base}/installed/demo/%2e%2e/demo/bundle",
    ]

    refused = [await http.get(path, headers=people.alice.cookie) for path in from_names]
    respelled = [await http.get(path, headers=people.alice.cookie) for path in other_spellings]
    install = await http.post(
        f"{base}/install", json={"source": "github:x/y"}, headers=people.alice.canvas(origin)
    )
    listing = await http.get(f"{base}/installed", headers=people.alice.cookie)

    # Canvas would import a bundle as a script in this origin, and the agent can write it: the
    # gateway answers the whole extension API itself, and lists nothing to import.
    assert [r.status_code for r in [*refused, install]] == [403] * 6
    assert [r.status_code for r in respelled] == [403, 403, 403, 400]
    assert (listing.status_code, listing.json()) == (200, {"canvas_extensions": []})
    assert not [seen for seen in ingress_a.requests if "canvas-extensions" in seen.path]


async def test_extension_listing_never_creates_or_starts_a_workspace(
    http, gateway, driver, people, monkeypatch
):
    looked_up = []
    own_workspace = gateway.proxy.own_workspace

    async def recording(*args, **kwargs):
        looked_up.append(args)
        return await own_workspace(*args, **kwargs)

    monkeypatch.setattr(gateway.proxy, "own_workspace", recording)

    polls = [
        await http.get("/api/canvas-extensions/installed", headers=people.alice.cookie)
        for _ in range(3)
    ]
    await asyncio.sleep(0.2)  # long enough for a triggered start to reach the driver

    assert [poll.json() for poll in polls] == [{"canvas_extensions": []}] * 3
    assert looked_up == [] and driver.start_calls == []
    assert await workspaces_of(gateway, people.alice.user) == []


async def test_expired_session_api_401_json(http, server, gateway, driver, people, origin):
    async with gateway.db() as db:
        await db.execute(
            update(Session)
            .where(Session.user_id == people.alice.user.id)
            .values(expires_at=clock.utcnow() - timedelta(seconds=1))
        )

    proxied = await http.get("/api/echo/x", headers=people.alice.cookie)
    edition = await http.get(f"{V1}/me", headers=people.alice.cookie)
    socket = await handshake_refusal(server, "/sockets/events/x", people.alice, origin)

    assert proxied.status_code == 401
    assert proxied.json() == {"detail": "Not authenticated"}
    for answer in (proxied, edition, socket):
        assert answer.headers["X-Edition-Auth"] == "login"
    assert edition.status_code == 401 and socket.status_code == 401
    assert driver.start_calls == []


async def test_upstream_401_relayed_without_login_marker(http, gateway, people):
    await running(gateway, people.alice, people.org)

    # The workspace even tries to mark its own 401 as the gateway's.
    r = await http.get(
        "/api/respond",
        params=[
            ("status", "401"),
            ("body", '{"detail": "upstream 401"}'),
            ("header", "X-Edition-Auth: login"),
        ],
        headers=people.alice.cookie,
    )

    assert r.status_code == 401
    assert r.json() == {"detail": "upstream 401"}
    assert "x-edition-auth" not in r.headers


async def test_edition_paths_never_proxied(http, gateway, people, origin, ingress_a):
    await running(gateway, people.alice, people.org)

    unknown = await http.get(f"{V1}/no-such-route", headers=people.alice.cookie)
    wrong_method = await http.delete(f"{V1}/me", headers=people.alice.canvas(origin))

    assert unknown.status_code == 404
    assert wrong_method.status_code == 404
    assert not [seen for seen in ingress_a.requests if seen.path.startswith("/api/edition")]


async def test_no_active_org_api_403_and_page_without_start(
    http, server, gateway, driver, people, origin
):
    carol = people.carol

    api = await http.get("/api/echo/x", headers=carol.cookie)
    page = await http.get("/", headers=carol.cookie)
    socket = await handshake_refusal(server, "/sockets/events/x", carol, origin)
    status = await http.get(f"{V1}/workspace/status", headers=carol.cookie)

    assert api.status_code == 403
    assert api.json() == {"detail": "No active organization"}
    assert page.status_code == 403
    assert "No active organization" in page.text and 'href="/logout"' in page.text
    assert socket.status_code == 403 and status.status_code == 403
    assert driver.start_calls == []
    assert await workspaces_of(gateway, carol.user) == []


async def test_proxied_traffic_records_activity(http, server, gateway, people, origin):
    alice_ws = await running(gateway, people.alice, people.org)
    bob_ws = await running(gateway, people.bob, people.org)
    long_ago = clock.utcnow() - timedelta(days=1)
    async with gateway.db() as db:
        await db.execute(update(Workspace).values(last_active_at=long_ago))

    await http.get("/api/echo/a", headers=people.alice.cookie)
    async with ws_connect(server, "/sockets/events/b", people.bob, origin) as sock:
        await sock.send("ping")
        await sock.recv()

    for ws in (alice_ws, bob_ws):
        last = clock.as_utc((await workspace_row(gateway, ws.id)).last_active_at)
        assert last > long_ago + timedelta(hours=23)


async def test_failing_activity_record_never_fails_the_answer(
    http, server, gateway, people, origin, caplog, monkeypatch
):
    await running(gateway, people.alice, people.org)

    async def database_gone(ws_id: str) -> None:
        raise RuntimeError("database is gone")

    monkeypatch.setattr(gateway.workspaces, "touch", database_gone)

    answer = await http.get("/api/echo/x", headers=people.alice.cookie)
    async with ws_connect(server, "/sockets/events/x", people.alice, origin) as sock:
        await sock.send("ping")
        echoed = json.loads(await sock.recv())

    assert (answer.status_code, answer.json()["path"]) == (200, "/api/echo/x")
    assert echoed == {"server": "ingress-a", "echo": "ping"}
    assert "Could not record workspace activity: RuntimeError" in caplog.text


# --- WebSocket proxy -------------------------------------------------------------------------


async def test_ws_auth_frame_rewritten(server, gateway, people, origin, ingress_a):
    ws = await running(gateway, people.alice, people.org)
    conversation = uuid.uuid4()
    auth = json.dumps({"type": "auth", "session_api_key": PLACEHOLDER})

    path = f"/sockets/events/{conversation}?resend_mode=all"
    async with ws_connect(server, path, people.alice, origin) as sock:
        await sock.send(auth)
        first = json.loads(await sock.recv())
        await sock.send(auth)
        second = json.loads(await sock.recv())

    seen = ingress_a.sockets[-1]
    assert (seen.path, seen.query) == (f"/sockets/events/{conversation}", "resend_mode=all")
    assert seen.headers_named("x-session-api-key") == [session_key(gateway, ws)]
    assert seen.header("cookie") is None
    assert json.loads(seen.frames[0]) == {
        "type": "auth",
        "session_api_key": session_key(gateway, ws),
    }
    assert seen.frames[1] == auth  # only the first frame is rewritten
    assert first == {"server": "ingress-a", "echo": seen.frames[0]}
    assert second == {"server": "ingress-a", "echo": auth}


async def test_ws_closes_both_ends_together(server, gateway, people, origin, ingress_a):
    await running(gateway, people.alice, people.org)

    async with ws_connect(server, "/sockets/events/x", people.alice, origin) as upstream_closes:
        await upstream_closes.send("close:4001")
        with pytest.raises(ConnectionClosed):
            await upstream_closes.recv()
    async with ws_connect(server, "/sockets/events/y", people.alice, origin) as client_closes:
        await client_closes.send("hello")
        await client_closes.recv()

    assert upstream_closes.close_code == 4001
    await until(lambda: ingress_a.sockets[-1].closed_with is not None)
    assert ingress_a.sockets[-1].closed_with == 1000


async def test_ws_frames_capped_at_16_mib(server, gateway, people, origin, ingress_a):
    await running(gateway, people.alice, people.org)
    too_big = 16 * 1024 * 1024 + 1

    async with ws_connect(server, "/sockets/events/x", people.alice, origin) as from_upstream:
        await from_upstream.send(f"big:{too_big}")
        with pytest.raises(ConnectionClosed):
            await from_upstream.recv()
    async with ws_connect(server, "/sockets/events/y", people.alice, origin) as to_upstream:
        await to_upstream.send("x" * too_big)
        with pytest.raises(ConnectionClosed):
            await to_upstream.recv()

    assert (from_upstream.close_code, to_upstream.close_code) == (1009, 1009)  # message too big
    assert ingress_a.sockets[-1].frames == []


async def test_ws_routes_only_to_callers_workspace(
    http, server, gateway, people, origin, ingress_a, ingress_b
):
    alice_ws = await running(gateway, people.alice, people.org)
    bob_ws = await running(gateway, people.bob, people.org)
    alice_key = session_key(gateway, alice_ws)
    alices_chat = uuid.uuid4()

    # Bob names Alice's conversation and presents her workspace key everywhere he can.
    path = f"/sockets/events/{alices_chat}?session_api_key={alice_key}"
    extra = {"X-Session-API-Key": alice_key, "X-Org-Id": people.org.id}
    async with ws_connect(server, path, people.bob, origin, **extra) as sock:
        await sock.send(json.dumps({"type": "auth", "session_api_key": alice_key}))
        reply = json.loads(await sock.recv())
    over_http = await http.get(
        f"/api/echo/conversations/{alices_chat}", headers={**people.bob.cookie, **extra}
    )

    assert reply["server"] == "ingress-b"
    assert over_http.json()["server"] == "ingress-b"
    seen = ingress_b.sockets[-1]
    assert seen.headers_named("x-session-api-key") == [session_key(gateway, bob_ws)]
    assert json.loads(seen.frames[0])["session_api_key"] == session_key(gateway, bob_ws)
    assert alice_key not in seen.query
    assert ingress_a.sockets == []
    assert not [r for r in ingress_a.requests if r.path.startswith("/api/echo")]


async def test_ws_cookie_without_allowed_origin_rejected(server, db, gateway, people, ingress_a):
    await running(gateway, people.alice, people.org)
    _, api_key = await ApiKeyService(db).create(people.alice.user, "cli")
    await db.commit()

    foreign = await handshake_refusal(server, "/sockets/events/x", people.alice, EVIL)
    missing = await handshake_refusal(server, "/sockets/events/x", people.alice, None)

    assert (foreign.status_code, missing.status_code) == (403, 403)
    assert ingress_a.sockets == []
    # An API key is not a browser credential: no Origin needed.
    bearer = {"Authorization": f"Bearer {api_key}"}
    async with ws_connect(server, "/sockets/events/x", None, None, **bearer) as sock:
        await sock.send("hello")
        assert json.loads(await sock.recv())["server"] == "ingress-a"


@EDITOR_ON
async def test_vscode_http_and_ws_cookie_passthrough_only_editor_cookies(
    http, server, gateway, driver, people, origin, editor
):
    await running(gateway, people.alice, people.org)
    host = origin.removeprefix("http://")
    jar = f"openhands_auth={people.alice.token}; {EDITOR_COOKIE}=digest; tracker=1"

    exchange = await http.get("/vscode/?tkn=key&folder=/projects", headers=people.alice.cookie)
    page = await http.get("/vscode/static/app.js", headers={"Cookie": jar})
    without = await http.get("/vscode/static/other.js", headers=people.alice.cookie)
    async with connect(
        f"{server.ws_url}/vscode/remote?reconnectionToken=1",
        additional_headers={"Cookie": jar},
        origin=origin,
        proxy=None,
    ) as sock:
        auth_like = json.dumps({"type": "auth", "session_api_key": PLACEHOLDER})
        await sock.send(auth_like)
        echoed = json.loads(await sock.recv())

    assert (exchange.status_code, exchange.headers["location"]) == (303, "/vscode/")
    assert exchange.headers.get_list("set-cookie") == [
        f"{EDITOR_COOKIE}=digest; Path=/vscode; HttpOnly"
    ]
    # The token URL must not leak through Referer from the editor's pages.
    assert exchange.headers["referrer-policy"] == page.headers["referrer-policy"] == "no-referrer"
    token_exchange = editor.requests[0]
    assert token_exchange.header("cookie") is None
    assert token_exchange.header("x-session-api-key") is None
    assert token_exchange.headers_named("x-forwarded-host") == [host]
    assert page.status_code == 200
    assert editor.seen("/vscode/static/app.js")[-1].headers_named("cookie") == [
        f"{EDITOR_COOKIE}=digest"
    ]
    # The gateway passed the editor's cookie on, and kept no copy to send for anyone else.
    assert without.status_code == 200
    assert editor.seen("/vscode/static/other.js")[-1].header("cookie") is None
    socket = editor.sockets[-1]
    assert socket.headers_named("cookie") == [f"{EDITOR_COOKIE}=digest"]
    assert socket.header("origin") == origin
    assert socket.headers_named("x-forwarded-host") == [host]
    assert socket.frames == [auth_like]  # the editor's frames are never rewritten
    assert echoed == {"server": "editor", "echo": auth_like}
    # With the editor on, workspaces run it and Canvas is told where it is.
    assert driver.envs[-1]["OH_ENABLE_VSCODE"] == "true"
    index = await http.get("/", headers=people.alice.cookie)
    assert 'window.__AGENT_CANVAS_VSCODE_BASE_PATH__="/vscode";' in index.text


async def test_editor_off_by_default(http, server, gateway, driver, people, origin, editor):
    await running(gateway, people.alice, people.org)

    page = await http.get("/vscode/?tkn=key", headers=people.alice.cookie)
    socket = await handshake_refusal(server, "/vscode/remote", people.alice, origin)
    index = await http.get("/", headers=people.alice.cookie)

    assert (page.status_code, socket.status_code) == (404, 404)
    assert editor.requests == [] and editor.sockets == []
    assert driver.envs[-1]["OH_ENABLE_VSCODE"] == "false"
    # Canvas hides its editor control when this origin names no editor path.
    assert index.status_code == 200
    assert "__AGENT_CANVAS_VSCODE_BASE_PATH__" not in index.text


@EDITOR_ON
async def test_service_workers_confined_to_the_editor(http, gateway, people, ingress_a, editor):
    await running(gateway, people.alice, people.org)
    cookie = people.alice.cookie
    as_worker = {**cookie, "Service-Worker": "script"}

    def widening(scope: str) -> dict:
        return {"params": {"header": f"Service-Worker-Allowed: {scope}"}, "headers": cookie}

    worker_from_api = await http.get("/api/sw.js", headers=as_worker)
    worker_from_editor = await http.get("/vscode/respond", headers=as_worker)
    worker_at_editor_root = await http.get("/vscode", params={"sw": "1"}, headers=as_worker)
    editor_root = await http.get("/vscode", headers=cookie)
    unscoped = await http.get("/vscode/respond", headers=cookie)
    from_api = await http.get("/api/respond", **widening("/"))
    from_editor = [
        await http.get("/vscode/respond", **widening(scope))
        for scope in (
            "/",
            "/vscode/stable/",
            "/vscode/%2e%2e/",
            "/vscode/x%3F/../..",
            "/vscode/x%23/../../",
            "/vscode/.\t./",
        )
    ]

    # A worker script from the workspace's API could control every page here, /login included.
    assert worker_from_api.status_code == 403
    assert ingress_a.seen("/api/sw.js") == []
    assert worker_from_editor.status_code == 200
    # A worker script at exactly /vscode would have / as its default scope.
    assert worker_at_editor_root.status_code == 403
    assert [seen.path for seen in editor.requests if seen.header("service-worker")] == [
        "/vscode/respond"
    ]
    assert (from_api.status_code, from_api.headers.get_list("service-worker-allowed")) == (200, [])
    # Every editor answer limits its workers to exactly /vscode/, whatever the editor asks for.
    for answer in (*from_editor, editor_root, unscoped):
        assert answer.headers.get_list("service-worker-allowed") == ["/vscode/"]


# --- readiness and Canvas --------------------------------------------------------------------


async def test_page_load_redirects_to_login(http, driver, people):
    anonymous = await http.get("/conversations/abc?tab=files")
    expired = await http.get("/", headers={"Cookie": "openhands_auth=not-a-session"})

    assert anonymous.status_code == 302
    assert anonymous.headers["location"] == "/login?returnTo=%2Fconversations%2Fabc%3Ftab%3Dfiles"
    assert (expired.status_code, expired.headers["location"]) == (302, "/login?returnTo=%2F")
    assert driver.start_calls == []


async def test_page_load_serves_starting_until_running(http, gateway, driver, people):
    release = hold_starts(driver)

    starting = await http.get("/conversations/abc", headers=people.alice.cookie)

    assert starting.status_code == 200
    assert 'data-testid="edition-starting"' in starting.text
    assert starting.headers["cache-control"] == "no-store"
    csp = starting.headers["content-security-policy"]
    nonce = re.search(r"script-src 'nonce-([^']+)'", csp).group(1)
    assert f'<script nonce="{nonce}">' in starting.text  # the status poll is allowed to run
    await until(lambda: len(driver.start_calls) == 1)
    status = await http.get(f"{V1}/workspace/status", headers=people.alice.cookie)
    assert status.json() == {"status": "starting", "error": None}
    again = await http.get("/", headers=people.alice.cookie)
    assert 'data-testid="edition-starting"' in again.text
    assert len(driver.start_calls) == 1

    release.set()
    await status_until(http, people.alice, "running")

    canvas = await http.get("/conversations/abc", headers=people.alice.cookie)
    assert 'id="root"' in canvas.text and "__AGENT_CANVAS_EDITION__" in canvas.text


async def test_canvas_index_injection_and_no_lock_to_cloud(http, gateway, people):
    await running(gateway, people.alice, people.org)

    pages = [
        await http.get(path, headers=people.alice.cookie)
        for path in ("/", "/conversations/abc", "/index.html")
    ]

    for page in pages:
        assert page.status_code == 200
        assert page.headers["cache-control"] == "no-store"
        assert page.text == pages[0].text
    html = pages[0].text
    injected = re.search(r"<script>(.*?)</script>", html, re.S)
    # Added before Canvas's first script, so the flags exist before any of its code runs.
    assert injected.start() == CANVAS_INDEX.index("<script")
    assert html.replace(injected.group(0), "", 1) == CANVAS_INDEX
    script = injected.group(1)
    assert "window.__AGENT_CANVAS_EDITION__=true;" in script
    assert f'window.__AGENT_CANVAS_SESSION_API_KEY__="{PLACEHOLDER}";' in script
    assert "window.__AGENT_CANVAS_DO_NOT_TRACK__=true;" in script
    assert "__AGENT_CANVAS_LOCK_TO_CLOUD__" not in html
    assert "__AGENT_CANVAS_AUTH_REQUIRED__" not in html


async def test_injected_script_seeds_onboarding_and_consent_only_where_absent(
    http, gateway, people
):
    await running(gateway, people.alice, people.org)
    html = (await http.get("/", headers=people.alice.cookie)).text
    script = re.search(r"<script>(.*?)</script>", html, re.S).group(1)

    fresh = run_in_page(script, {})
    chosen = {"openhands-telemetry-consent": "granted", "openhands-onboarded": "0"}
    kept = run_in_page(script, chosen)

    assert fresh["globals"] == {
        "__AGENT_CANVAS_EDITION__": True,
        "__AGENT_CANVAS_SESSION_API_KEY__": PLACEHOLDER,
        "__AGENT_CANVAS_DO_NOT_TRACK__": True,
    }
    # The onboarding and consent choices, as tests/e2e/mock-llm/utils/mock-llm-helpers.ts sets them
    assert fresh["storage"] == {
        "analytics-consent": "false",
        "openhands-telemetry-consent": "denied",
        "openhands-telemetry-first-use": "true",
        "openhands-onboarded": "1",
    }
    assert kept["storage"] == {**fresh["storage"], **chosen}


async def test_assets_cached_immutable_everything_else_not(http, canvas_dir):
    asset = await http.get(ASSET)
    icon = await http.get("/favicon.ico")
    missing = await http.get("/assets/missing.js")

    assert asset.status_code == 200
    assert asset.text == (canvas_dir / ASSET.lstrip("/")).read_text()
    assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert (icon.status_code, icon.headers["cache-control"]) == (200, "no-cache")
    assert missing.status_code == 404


async def test_dotfiles_never_served(http, canvas_dir, people):
    (canvas_dir / ".env").write_text("SECRET=1")
    (canvas_dir / "assets" / ".cache").mkdir()
    (canvas_dir / "assets" / ".cache" / "chunk.js").write_text("secret()")

    answers = [
        await http.get(path, headers=people.alice.cookie)
        for path in ("/.env", "/assets/.cache/chunk.js", "/%2eenv")
    ]

    assert [r.status_code for r in answers] == [404, 404, 404]


async def test_api_503_while_starting(http, server, gateway, driver, people, origin, ingress_a):
    release = hold_starts(driver)

    first = await http.get("/api/echo/search", headers=people.alice.cookie)

    assert first.status_code == 503
    assert first.json() == {"detail": "Workspace is starting"}
    assert first.headers["retry-after"] == "3"
    await until(lambda: len(driver.start_calls) == 1)
    again = await http.get("/api/echo/search", headers=people.alice.cookie)
    socket = await handshake_refusal(server, "/sockets/events/x", people.alice, origin)
    assert (again.status_code, socket.status_code) == (503, 503)
    assert socket.headers["Retry-After"] == "3"
    assert len(driver.start_calls) == 1
    assert ingress_a.seen("/api/echo/search") == []

    release.set()
    await status_until(http, people.alice, "running")
    assert (await http.get("/api/echo/search", headers=people.alice.cookie)).status_code == 200


async def test_failed_start_waits_for_retry_or_cool_down(
    http, server, gateway, driver, people, origin
):
    driver.fail_start = RuntimeError("docker said s3cr3t")

    first = await http.get("/api/echo/x", headers=people.alice.cookie)
    status = await status_until(http, people.alice, "error")
    api = await http.get("/api/echo/x", headers=people.alice.cookie)
    page = await http.get("/", headers=people.alice.cookie)
    socket = await handshake_refusal(server, "/sockets/events/x", people.alice, origin)

    assert (first.status_code, first.headers["retry-after"]) == (503, "3")
    assert status == {"status": "error", "error": START_FAILED}
    # Right after a failure nothing restarts it by itself: the answers report the failure.
    assert (api.status_code, api.json()) == (503, {"detail": START_FAILED, "status": "error"})
    assert 0 < int(api.headers["retry-after"]) <= 60
    assert (page.status_code, socket.status_code) == (200, 503)
    assert START_FAILED in page.text and "s3cr3t" not in page.text
    assert len(driver.start_calls) == 1

    # The starting page's "Try again" starts it at once...
    retry = await http.post(
        f"{V1}/workspace/start",
        headers={**people.alice.cookie, "Origin": origin, "X-Requested-With": "openhands-edition"},
    )
    assert retry.status_code == 202
    await until(lambda: len(driver.start_calls) == 2)
    await status_until(http, people.alice, "error")
    # ...and so does traffic once the cool-down is over.
    async with gateway.db() as db:
        await db.execute(
            update(Workspace)
            .where(Workspace.user_id == people.alice.user.id)
            .values(status_changed_at=clock.utcnow() - timedelta(minutes=10))
        )
    later = await http.get("/api/echo/x", headers=people.alice.cookie)
    assert later.json() == {"detail": "Workspace is starting"}
    await until(lambda: len(driver.start_calls) == 3)


async def test_unreachable_workspace_untouched_and_restart_recovers(
    http, gateway, driver, people, origin, ingress_a, editor
):
    ws = await running(gateway, people.alice, people.org)
    key = session_key(gateway, ws)
    long_ago = clock.utcnow() - timedelta(days=1)
    async with gateway.db() as db:
        await db.execute(update(Workspace).values(last_active_at=long_ago))
    # Its container runs, but nothing answers on its ingress any more...
    driver.upstreams[people.alice.user.id] = (nowhere(), "")

    async def answers_again() -> None:  # ...until the container starts again.
        driver.route(people.alice.user.id, ingress_a, editor)

    driver.start_hook = answers_again
    writes = {**people.alice.cookie, "Origin": origin, "X-Requested-With": "openhands-edition"}

    api = await http.get("/api/echo/x", headers=people.alice.cookie)
    status = await http.get(f"{V1}/workspace/status", headers=people.alice.cookie)
    page = await http.get("/", headers=people.alice.cookie)
    started = await http.post(f"{V1}/workspace/start", headers=writes)
    await asyncio.sleep(0.2)  # long enough for any start it triggered to reach the driver

    not_answering = api.json()["detail"]
    assert (api.status_code, api.json()["status"]) == (503, "running")
    assert not_answering != "Workspace is starting"
    assert status.json() == {"status": "running", "error": not_answering}
    # The starting page shows it, and its "Try again" restarts a running workspace.
    assert not_answering in page.text and 'data-status="running"' in page.text
    assert "not responding" in starting_message(page.text)
    assert "could not be started" not in starting_message(page.text)
    assert '"/api/edition/v1/workspace/restart"' in page.text
    assert started.status_code == 202 and len(driver.start_calls) == 1  # a start changes nothing
    last_active = clock.as_utc((await workspace_row(gateway, ws.id)).last_active_at)
    assert last_active < long_ago + timedelta(seconds=1)  # an unanswered request is no activity

    restart = await http.post(f"{V1}/workspace/restart", headers=writes)

    assert restart.status_code == 202
    await until(lambda: len(driver.start_calls) == 2)
    assert await status_until(http, people.alice, "running", clear=True)
    assert ("stop", ws.id) in driver.calls
    assert (await http.get("/api/echo/x", headers=people.alice.cookie)).status_code == 200
    assert session_key(gateway, await workspace_row(gateway, ws.id)) == key  # keys kept


async def test_dead_workspace_started_again_answers_without_restart(
    http, gateway, driver, people, ingress_a, editor
):
    ws = await running(gateway, people.alice, people.org)
    # Its container died, and nothing answers on its ingress...
    driver.containers[ws.id].status = "exited"
    driver.upstreams[people.alice.user.id] = (nowhere(), "")

    async def answers_again() -> None:  # ...until the container starts again.
        driver.route(people.alice.user.id, ingress_a, editor)

    driver.start_hook = answers_again

    unanswered = await http.get("/api/echo/x", headers=people.alice.cookie)

    # The start that request triggered brings it back: a new run, no longer reported.
    assert unanswered.status_code == 503
    assert await status_until(http, people.alice, "running", clear=True)
    page = await http.get("/", headers=people.alice.cookie)
    assert "__AGENT_CANVAS_EDITION__" in page.text
    assert len(driver.start_calls) == 2 and ("stop", ws.id) not in driver.calls


@EDITOR_ON
async def test_editor_not_answering_alone_is_no_workspace_failure(
    http, gateway, driver, people, ingress_a
):
    await running(gateway, people.alice, people.org)
    driver.upstreams[people.alice.user.id] = (ingress_a.url, nowhere())

    editor_page = await http.get("/vscode/", headers=people.alice.cookie)
    status = await http.get(f"{V1}/workspace/status", headers=people.alice.cookie)
    await asyncio.sleep(0.2)  # long enough for a triggered start to reach the driver

    # The workspace still answers its liveness check: only that request failed.
    assert editor_page.status_code == 502
    assert status.json() == {"status": "running", "error": None}
    assert len(driver.start_calls) == 1


async def test_not_answering_rechecked_then_forgotten(
    http, gateway, driver, people, ingress_a, editor, monkeypatch
):
    ws = await running(gateway, people.alice, people.org)
    status = f"{V1}/workspace/status"
    driver.upstreams[people.alice.user.id] = (nowhere(), "")

    await http.get("/api/echo/x", headers=people.alice.cookie)
    reported = (await http.get(status, headers=people.alice.cookie)).json()
    # It answers again by itself, with no restart: the next report checks, and forgets it.
    driver.route(people.alice.user.id, ingress_a, editor)
    recovered = (await http.get(status, headers=people.alice.cookie)).json()
    page = await http.get("/", headers=people.alice.cookie)
    # Unreachable again: remembered, but not for long.
    driver.upstreams[people.alice.user.id] = (nowhere(), "")
    await http.get("/api/echo/x", headers=people.alice.cookie)
    again = (await http.get(status, headers=people.alice.cookie)).json()
    later = clock.utcnow() + timedelta(seconds=31)
    monkeypatch.setattr(clock, "utcnow", lambda: later)
    expired = (await http.get(status, headers=people.alice.cookie)).json()

    assert reported == again == {"status": "running", "error": WORKSPACE_NOT_ANSWERING}
    assert recovered == expired == {"status": "running", "error": None}
    assert "__AGENT_CANVAS_EDITION__" in page.text
    assert len(driver.start_calls) == 1 and ("stop", ws.id) not in driver.calls


async def test_restart_is_a_start_unless_the_workspace_is_not_answering(
    http, gateway, driver, people, origin, ingress_a, editor
):
    writes = {**people.alice.cookie, "Origin": origin, "X-Requested-With": "openhands-edition"}

    first = await http.post(f"{V1}/workspace/restart", headers=writes)
    await status_until(http, people.alice, "running")
    again = await http.post(f"{V1}/workspace/restart", headers=writes)
    # Reported as not answering, then answering again by itself before "Try again".
    driver.upstreams[people.alice.user.id] = (nowhere(), "")
    await http.get("/api/echo/x", headers=people.alice.cookie)
    driver.route(people.alice.user.id, ingress_a, editor)
    recovered = await http.post(f"{V1}/workspace/restart", headers=writes)
    await asyncio.sleep(0.2)  # long enough for anything it triggered to reach the driver

    # Stopped, it starts; running and answering, nothing happens to it.
    assert (first.status_code, first.json()) == (202, {"status": "starting"})
    assert again.json() == recovered.json() == {"status": "running"}
    assert len(driver.start_calls) == 1
    assert [call for call in driver.calls if call[0] == "stop"] == []


async def test_head_page_load_never_starts(http, driver, people):
    head = await http.head("/conversations/abc", headers=people.alice.cookie)
    await asyncio.sleep(0.2)  # long enough for a triggered start to reach the driver

    assert head.status_code == 200
    assert driver.start_calls == []


async def test_workspace_status_reads_without_starting_and_start_returns_202(
    http, gateway, driver, people, origin
):
    status = await http.get(f"{V1}/workspace/status", headers=people.alice.cookie)
    forged = await http.post(f"{V1}/workspace/start", headers=people.alice.cookie)
    forged_restart = await http.post(f"{V1}/workspace/restart", headers=people.alice.cookie)

    assert status.status_code == 200
    assert status.json() == {"status": "stopped", "error": None}
    assert forged.status_code == forged_restart.status_code == 403
    assert driver.start_calls == []
    assert await workspaces_of(gateway, people.alice.user) == []

    started = await http.post(
        f"{V1}/workspace/start",
        headers={**people.alice.cookie, "Origin": origin, "X-Requested-With": "test"},
    )

    assert started.status_code == 202
    await status_until(http, people.alice, "running")


# --- internal webhooks -----------------------------------------------------------------------


def webhook(ws: Workspace, kind: str) -> str:
    return f"/internal/workspaces/{ws.id}/webhooks/{kind}"


async def conversations(gateway: GatewayState) -> set[tuple]:
    async with gateway.db() as db:
        rows = (await db.execute(select(Conversation))).scalars()
        return {(c.workspace_id, c.id, c.user_id, c.org_id, c.title) for c in rows}


async def test_internal_webhook_records_owner_and_cannot_reassign(internal_client, gateway, people):
    org = people.org
    alice_ws = await gateway.workspaces.get_or_create(people.alice.user, org)
    bob_ws = await gateway.workspaces.get_or_create(people.bob.user, org)
    chat = uuid.uuid4()

    def token(ws: Workspace) -> dict[str, str]:
        return {"X-Edition-Webhook-Token": keys.webhook_token(gateway.crypto, ws)}

    claimed = await internal_client.post(
        webhook(alice_ws, "conversations"),
        headers=token(alice_ws),
        json={"id": str(chat), "title": "Trip", "user_id": people.bob.user.id, "org_id": "x"},
    )
    copied = await internal_client.post(
        webhook(bob_ws, "conversations"),
        headers=token(bob_ws),
        json={"id": str(chat), "title": "Bob's"},
    )
    events = await internal_client.post(
        webhook(alice_ws, f"events/{chat.hex}"), headers=token(alice_ws), json=[{"kind": "x"}]
    )

    assert (claimed.status_code, copied.status_code, events.status_code) == (204, 204, 204)
    # Owners come from each workspace's row; the payload cannot name them, and Bob's workspace
    # reporting the same id gets a row of its own instead of taking Alice's.
    assert await conversations(gateway) == {
        (alice_ws.id, str(chat), people.alice.user.id, org.id, "Trip"),
        (bob_ws.id, str(chat), people.bob.user.id, org.id, "Bob's"),
    }
    assert (await workspace_row(gateway, alice_ws.id)).last_active_at is not None


async def test_internal_webhook_bad_token_401(internal_client, gateway, people):
    alice_ws = await gateway.workspaces.get_or_create(people.alice.user, people.org)
    bob_ws = await gateway.workspaces.get_or_create(people.bob.user, people.org)
    alice_token = keys.webhook_token(gateway.crypto, alice_ws)
    chat = uuid.uuid4()
    unknown = SimpleNamespace(id=str(uuid.uuid4()))

    answers = [
        await internal_client.post(webhook(ws, kind), headers=headers, json=body)
        for ws, headers in (
            (alice_ws, {}),
            (alice_ws, {"X-Edition-Webhook-Token": "wrong"}),
            (bob_ws, {"X-Edition-Webhook-Token": alice_token}),
            (unknown, {"X-Edition-Webhook-Token": alice_token}),
        )
        for kind, body in (("conversations", {"id": str(chat)}), (f"events/{chat.hex}", []))
    ]

    assert {r.status_code for r in answers} == {401}
    assert await conversations(gateway) == set()


async def test_internal_webhook_body_capped(internal_client, gateway, people):
    ws = await gateway.workspaces.get_or_create(people.alice.user, people.org)
    token = {"X-Edition-Webhook-Token": keys.webhook_token(gateway.crypto, ws)}
    huge = {"id": str(uuid.uuid4()), "title": "x" * (1024 * 1024)}

    declared = await internal_client.post(webhook(ws, "conversations"), headers=token, json=huge)
    streamed = await internal_client.post(
        webhook(ws, "conversations"),
        headers=token,
        content=_chunks(json.dumps(huge).encode()),  # no Content-Length to go by
    )

    assert (declared.status_code, streamed.status_code) == (413, 413)
    assert await conversations(gateway) == set()


async def _chunks(data: bytes, size: int = 64 * 1024):
    for start in range(0, len(data), size):
        yield data[start : start + size]
