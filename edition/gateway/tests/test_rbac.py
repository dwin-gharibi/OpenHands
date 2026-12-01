"""Org RBAC, request identity and CSRF.

Throwaway routes mounted on the public app exercise the real dependencies end to end.
"""

from typing import Annotated

import pytest
from fastapi import APIRouter, Depends, Request, WebSocket
from sqlalchemy.ext.asyncio import AsyncSession

from edition_gateway.db.session import get_db, session_scope
from edition_gateway.identity.api_keys import ApiKeyService
from edition_gateway.identity.orgs import OrgService
from edition_gateway.identity.sessions import SessionService
from edition_gateway.identity.users import UserService
from edition_gateway.rbac.csrf import enforce_csrf_form, enforce_ws_origin, normalize_origin
from edition_gateway.rbac.deps import current_identity, optional_identity, require
from edition_gateway.rbac.identity import (
    RequestIdentity,
    resolve_identity,
    revoke_session_cookie,
)
from edition_gateway.rbac.permissions import ORG_ROLE_PERMISSIONS, OrgPermission

ALLOWED_ORIGIN = "http://testserver"  # settings.allowed_origins defaults to the public URL origin
EVIL_ORIGIN = "https://evil.example"

ALL_PERMISSIONS = {
    "org.view",
    "org.edit",
    "org.delete",
    "members.view",
    "members.manage",
    "members.manage_owners",
    "teams.view",
    "teams.manage",
    "llm.view_models",
    "llm.manage",
    "budgets.view_org",
    "budgets.manage",
    "sso.manage",
    "bots.manage",
    "audit.view",
    "workspaces.manage",
}
ADMIN_PERMISSIONS = {
    "org.view",
    "org.edit",
    "members.view",
    "members.manage",
    "teams.view",
    "teams.manage",
    "llm.view_models",
    "llm.manage",
    "budgets.view_org",
    "budgets.manage",
    "bots.manage",
    "audit.view",
    "workspaces.manage",
}
MEMBER_PERMISSIONS = {"org.view", "members.view", "teams.view", "llm.view_models"}

router = APIRouter(prefix="/t")


@router.get("/whoami")
async def whoami(identity: Annotated[RequestIdentity, Depends(current_identity)]) -> dict:
    return {
        "user": identity.user.email,
        "org": identity.org.name if identity.org else None,
        "role": identity.membership.role if identity.membership else None,
        "auth": identity.auth,
        "session": identity.session is not None,
        "api_key": identity.api_key.name if identity.api_key else None,
        "permissions": sorted(identity.permissions),
        "ip": identity.ip,
    }


@router.get("/manage-members")
@router.get("/orgs/{org_id}/manage-members")
async def manage_members(
    identity: Annotated[RequestIdentity, Depends(require(OrgPermission.MEMBERS_MANAGE))],
) -> dict:
    return {"org": identity.org.name}


@router.api_route("/write", methods=["GET", "POST"])
async def write(identity: Annotated[RequestIdentity, Depends(current_identity)]) -> dict:
    return {"auth": identity.auth}


@router.post("/form")
async def form_post(
    request: Request, identity: Annotated[RequestIdentity | None, Depends(optional_identity)]
) -> dict:
    enforce_csrf_form(request, identity)
    return {"ok": True}


@router.post("/logout")
async def logout(request: Request, db: Annotated[AsyncSession, Depends(get_db)]) -> dict:
    revoked = await revoke_session_cookie(request, db, request.app.state.gateway.settings)
    return {"revoked": len(revoked)}


@router.get("/maybe")
async def maybe(identity: Annotated[RequestIdentity | None, Depends(optional_identity)]) -> dict:
    return {"user": identity.user.email if identity else None}


@router.get("/twice")
async def twice(
    first: Annotated[RequestIdentity | None, Depends(optional_identity, use_cache=False)],
    second: Annotated[RequestIdentity | None, Depends(optional_identity, use_cache=False)],
) -> dict:
    return {"same": first is not None and first is second}


@router.websocket("/ws")
async def ws(websocket: WebSocket) -> None:
    gateway = websocket.app.state.gateway
    async with session_scope(gateway.sessionmaker) as db:
        identity = await resolve_identity(websocket, db, gateway.settings)
    if identity is None:
        await websocket.close(code=1008)
        return
    enforce_ws_origin(websocket, identity)
    await websocket.accept()
    await websocket.send_json({"auth": identity.auth})
    await websocket.close()


@pytest.fixture
def app(public_app):
    public_app.include_router(router)
    return public_app


@pytest.fixture
def api(app, client):
    return client


def cookie(raw: str) -> dict[str, str]:
    return {"Cookie": f"openhands_auth={raw}"}


def bearer(raw: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {raw}"}


async def new_session(db, settings, user, org=None) -> str:
    sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
    _, raw = await sessions.create(user, org.id if org else None, "pytest")
    return raw


async def new_key(db, user, org=None, name="key") -> str:
    _, raw = await ApiKeyService(db).create(user, name, org_id=org.id if org else None)
    return raw


async def ws_handshake(app, path: str, headers: dict[str, str]) -> list[dict]:
    """Run one WebSocket handshake through the ASGI app; return the messages it sent."""
    sent: list[dict] = []
    inbox = [{"type": "websocket.connect"}]

    async def receive() -> dict:
        return inbox.pop(0) if inbox else {"type": "websocket.disconnect", "code": 1000}

    async def send(message: dict) -> None:
        sent.append(message)

    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "ws",
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 50000),
        "root_path": "",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"host", b"testserver")]
        + [(name.lower().encode(), value.encode()) for name, value in headers.items()],
        "subprotocols": [],
    }
    await app(scope, receive, send)
    return sent


def test_role_matrix_exact():
    assert {p.value for p in OrgPermission} == ALL_PERMISSIONS
    assert {role: {p.value for p in perms} for role, perms in ORG_ROLE_PERMISSIONS.items()} == {
        "owner": ALL_PERMISSIONS,
        "admin": ADMIN_PERMISSIONS,
        "member": MEMBER_PERMISSIONS,
    }


async def test_cookie_identity_and_active_org(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    bob = await users.create("bob@x.com")
    acme = await orgs.create("Acme", alice)
    beta = await orgs.create("Beta", bob)
    await orgs.add_member(beta, alice, "member")
    session = await new_session(db, settings, alice, beta)
    await db.commit()

    r = await api.get("/t/whoami", headers=cookie(session))
    assert r.status_code == 200
    assert r.json() == {
        "user": "alice@x.com",
        "org": "Beta",
        "role": "member",
        "auth": "session",
        "session": True,
        "api_key": None,
        "permissions": sorted(MEMBER_PERMISSIONS),
        "ip": "127.0.0.1",
    }
    # X-Org-Id picks another org the person belongs to over the session's active org.
    r = await api.get("/t/whoami", headers={**cookie(session), "X-Org-Id": acme.id})
    assert r.status_code == 200
    assert (r.json()["org"], r.json()["role"]) == ("Acme", "owner")


async def test_bearer_key_identity(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    bob = await users.create("bob@x.com")
    acme = await orgs.create("Acme", alice)
    await orgs.add_member(acme, bob, "member")
    key = await new_key(db, alice, name="cli")
    bob_session = await new_session(db, settings, bob, acme)
    await db.commit()

    r = await api.get("/t/whoami", headers=bearer(key))
    assert r.status_code == 200
    assert r.json() == {
        "user": "alice@x.com",
        "org": "Acme",
        "role": "owner",
        "auth": "api_key",
        "session": False,
        "api_key": "cli",
        "permissions": sorted(ALL_PERMISSIONS),
        "ip": "127.0.0.1",
    }
    r = await api.get("/t/whoami", headers={"Authorization": f"bearer {key}"})  # any case
    assert r.json()["auth"] == "api_key"
    # The cookie is tried first; an unusable cookie falls through to the key.
    r = await api.get("/t/whoami", headers={**cookie(bob_session), **bearer(key)})
    assert (r.json()["user"], r.json()["auth"]) == ("bob@x.com", "session")
    r = await api.get("/t/whoami", headers={**cookie("stale-token"), **bearer(key)})
    assert (r.json()["user"], r.json()["auth"]) == ("alice@x.com", "api_key")


async def test_bound_key_wrong_org_header_403(api, db):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    acme = await orgs.create("Acme", alice)
    beta = await orgs.create("Beta", alice)
    key = await new_key(db, alice, org=beta)
    await db.commit()

    r = await api.get("/t/whoami", headers={**bearer(key), "X-Org-Id": acme.id})
    assert r.status_code == 403
    assert r.json() == {"detail": "API key is bound to a different organization"}
    for headers in (bearer(key), {**bearer(key), "X-Org-Id": beta.id}):
        r = await api.get("/t/whoami", headers=headers)
        assert r.status_code == 200
        assert r.json()["org"] == "Beta"


async def test_session_api_key_header_is_not_a_credential(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    acme = await orgs.create("Acme", alice)
    key = await new_key(db, alice)
    session = await new_session(db, settings, alice, acme)
    await db.commit()

    # Both are live credentials where they belong ...
    assert (await api.get("/t/whoami", headers=bearer(key))).status_code == 200
    assert (await api.get("/t/whoami", headers=cookie(session))).status_code == 200
    # ... but never in X-Session-API-Key, where Canvas sends its placeholder.
    for value in (key, session, "edition-session"):
        r = await api.get("/t/whoami", headers={"X-Session-API-Key": value})
        assert r.status_code == 401
        assert r.json() == {"detail": "Not authenticated"}


async def test_suspended_org_403(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    acme = await orgs.create("Acme", alice)
    session = await new_session(db, settings, alice, acme)
    key = await new_key(db, alice)
    acme_key = await new_key(db, alice, org=acme)
    root = await users.create("root@x.com", is_instance_admin=True)
    root_key = await new_key(db, root)
    acme.status = "suspended"
    await db.commit()

    # An explicitly named org: X-Org-Id, the key's bound org, the route's org.
    # (The session's own active org falls back instead; see the tests below.)
    for path, headers in (
        ("/t/whoami", {**cookie(session), "X-Org-Id": acme.id}),
        ("/t/whoami", {**bearer(key), "X-Org-Id": acme.id}),
        ("/t/whoami", {**bearer(root_key), "X-Org-Id": acme.id}),  # instance admins too
        ("/t/whoami", bearer(acme_key)),
        (f"/t/orgs/{acme.id}/manage-members", cookie(session)),
    ):
        r = await api.get(path, headers=headers)
        assert r.status_code == 403
        assert r.json() == {"detail": "Organization is suspended"}


async def test_suspended_active_org_falls_back_to_other_membership(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    owner = await users.create("owner@x.com")
    alice = await users.create("alice@x.com")
    acme, beta, gamma = [await orgs.create(name, owner) for name in ("Acme", "Beta", "Gamma")]
    await orgs.add_member(acme, alice, "member")
    await orgs.add_member(beta, alice, "member")
    await orgs.add_member(gamma, alice, "admin")
    in_acme = await new_session(db, settings, alice, acme)
    in_beta = await new_session(db, settings, alice, beta)
    acme.status = "suspended"  # the org itself
    await orgs.set_member_status(beta, alice, "suspended")  # only her membership
    await db.commit()

    for session in (in_acme, in_beta):
        r = await api.get("/t/whoami", headers=cookie(session))
        assert r.status_code == 200
        assert (r.json()["org"], r.json()["role"]) == ("Gamma", "admin")


async def test_suspended_active_org_without_other_membership_resolves_without_org(
    api, db, settings
):
    users, orgs = UserService(db), OrgService(db)
    owner = await users.create("owner@x.com")
    alice = await users.create("alice@x.com")
    bob = await users.create("bob@x.com")
    acme = await orgs.create("Acme", owner)
    beta = await orgs.create("Beta", owner)
    await orgs.add_member(acme, alice, "member")
    await orgs.add_member(beta, bob, "member")
    sessions = [
        await new_session(db, settings, alice, acme),
        await new_session(db, settings, bob, beta),
    ]
    acme.status = "suspended"
    await orgs.set_member_status(beta, bob, "suspended")
    await db.commit()

    for session in sessions:
        r = await api.get("/t/whoami", headers=cookie(session))
        assert r.status_code == 200
        assert (r.json()["org"], r.json()["role"], r.json()["permissions"]) == (None, None, [])
        r = await api.get("/t/manage-members", headers=cookie(session))
        assert r.status_code == 403
        assert r.json() == {"detail": "Missing permission: members.manage"}


async def test_member_lacks_members_manage(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    owner = await users.create("owner@x.com")
    acme = await orgs.create("Acme", owner)
    admin = await users.create("admin@x.com")
    member = await users.create("member@x.com")
    await orgs.add_member(acme, admin, "admin")
    await orgs.add_member(acme, member, "member")
    admin_session = await new_session(db, settings, admin, acme)
    member_session = await new_session(db, settings, member, acme)
    await db.commit()

    r = await api.get("/t/manage-members", headers=cookie(member_session))
    assert r.status_code == 403
    assert r.json() == {"detail": "Missing permission: members.manage"}
    r = await api.get("/t/manage-members", headers=cookie(admin_session))
    assert r.status_code == 200
    assert r.json() == {"org": "Acme"}


async def test_instance_admin_all_permissions(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    owner = await users.create("owner@x.com")
    acme = await orgs.create("Acme", owner)
    beta = await orgs.create("Beta", owner)
    root = await users.create("root@x.com", is_instance_admin=True)
    await orgs.add_member(beta, root, "member")
    session = await new_session(db, settings, root, beta)
    await db.commit()

    # Only a member of Beta, yet allowed to manage its members.
    r = await api.get("/t/manage-members", headers=cookie(session))
    assert r.status_code == 200
    assert r.json() == {"org": "Beta"}
    # Not a member of Acme at all, yet holds every permission there.
    r = await api.get("/t/whoami", headers={**cookie(session), "X-Org-Id": acme.id})
    assert r.status_code == 200
    assert (r.json()["org"], r.json()["role"]) == ("Acme", None)
    assert set(r.json()["permissions"]) == ALL_PERMISSIONS


async def test_csrf_json_blocks_cross_origin_cookie_write(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    acme = await orgs.create("Acme", alice)
    session = await new_session(db, settings, alice, acme)
    key = await new_key(db, alice)
    await db.commit()
    jar = cookie(session)

    for headers in (
        {**jar, "Origin": EVIL_ORIGIN, "X-Requested-With": "openhands-edition"},
        {**jar, "Origin": "http://testserver:8080", "X-Requested-With": "openhands-edition"},
        {**jar, "Origin": "https://testserver", "X-Requested-With": "openhands-edition"},
        {**jar, "X-Requested-With": "openhands-edition"},  # no Origin
        # The Referer fallback is for HTML forms only.
        {**jar, "Referer": f"{ALLOWED_ORIGIN}/", "X-Requested-With": "openhands-edition"},
        {**jar, "Origin": "null", "X-Requested-With": "openhands-edition"},
        {**jar, "Origin": ALLOWED_ORIGIN},  # no X-Requested-With / X-Session-API-Key
    ):
        r = await api.post("/t/write", headers=headers, json={})
        assert r.status_code == 403
        assert r.json() == {"detail": "Cross-site request blocked"}
    for headers in (
        {**jar, "Origin": ALLOWED_ORIGIN, "X-Requested-With": "openhands-edition"},
        {**jar, "Origin": "HTTP://TestServer:80", "X-Session-API-Key": "edition-session"},
    ):
        r = await api.post("/t/write", headers=headers, json={})
        assert r.status_code == 200
        assert r.json() == {"auth": "session"}
    # Safe methods and API-key requests are exempt.
    r = await api.get("/t/write", headers={**jar, "Origin": EVIL_ORIGIN})
    assert r.status_code == 200
    r = await api.post("/t/write", headers={**bearer(key), "Origin": EVIL_ORIGIN}, json={})
    assert r.status_code == 200
    assert r.json() == {"auth": "api_key"}


async def test_csrf_form_allows_same_origin_form_post(api, db):
    alice = await UserService(db).create("alice@x.com")
    key = await new_key(db, alice)
    await db.commit()
    form = {"email": "alice@x.com", "password": "pw"}
    for headers in (
        {"Origin": ALLOWED_ORIGIN},
        {"Referer": f"{ALLOWED_ORIGIN}/login?returnTo=/"},  # Origin absent: Referer's origin
    ):
        r = await api.post("/t/form", data=form, headers=headers)
        assert r.status_code == 200
    for headers in (
        {"Origin": EVIL_ORIGIN},
        {"Referer": f"{EVIL_ORIGIN}/login"},
        {"Referer": "http://evil.example\\@testserver/login"},  # browsers read host evil.example
        {},
        {"Origin": "null", "Referer": f"{ALLOWED_ORIGIN}/login"},  # Origin wins when present
    ):
        r = await api.post("/t/form", data=form, headers=headers)
        assert r.status_code == 403
        assert r.json() == {"detail": "Cross-site request blocked"}
    # A post authenticated by an API key is exempt.
    r = await api.post("/t/form", data=form, headers={**bearer(key), "Origin": EVIL_ORIGIN})
    assert r.status_code == 200


@pytest.mark.parametrize(
    ("value", "from_url", "origin"),
    [
        # An Origin header value: exactly scheme://host[:port].
        ("HTTP://TestServer:80", False, "http://testserver"),
        ("https://example.com:8443", False, "https://example.com:8443"),
        ("http://[::1]:8080", False, "http://[::1]:8080"),
        ("http://testserver/", False, None),
        ("http://evil.example\\@testserver", False, None),
        ("http://testserver\\evil.example", False, None),  # browsers: host testserver
        ("http://user:pw@testserver", False, None),
        ("http://example.com:99999", False, None),
        ("ftp://example.com", False, None),
        ("null", False, None),
        ("", False, None),
        # The origin of a URL such as a Referer.
        ("HTTPS://Example.COM:443/login?returnTo=/", True, "https://example.com"),
        ("http://evil.example\\@testserver/login", True, None),
        ("http://user@testserver/login", True, None),
    ],
)
def test_normalize_origin(value, from_url, origin):
    assert normalize_origin(value, from_url=from_url) == origin


async def test_ws_origin_required_for_cookie_auth(app, db, settings):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    acme = await orgs.create("Acme", alice)
    session = await new_session(db, settings, alice, acme)
    key = await new_key(db, alice)
    await db.commit()
    jar = cookie(session)

    for headers in (jar, {**jar, "Origin": EVIL_ORIGIN}):
        sent = await ws_handshake(app, "/t/ws", headers)
        assert sent[0] == {
            "type": "websocket.close",
            "code": 1008,
            "reason": "Cross-site request blocked",
        }
    for headers, auth in (({**jar, "Origin": ALLOWED_ORIGIN}, "session"), (bearer(key), "api_key")):
        sent = await ws_handshake(app, "/t/ws", headers)
        assert sent[0]["type"] == "websocket.accept"
        assert sent[1] == {"type": "websocket.send", "text": f'{{"auth":"{auth}"}}'}


async def test_missing_or_invalid_credential_401(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
    alice = await users.create("alice@x.com")
    acme = await orgs.create("Acme", alice)
    key = await new_key(db, alice)
    session = await new_session(db, settings, alice, acme)
    revoked, revoked_raw = await sessions.create(alice, acme.id, None)
    await sessions.revoke(revoked)
    await db.commit()

    assert (await api.get("/t/whoami", headers=cookie(session))).status_code == 200
    for headers in (
        {},
        cookie("not-a-session"),
        cookie(revoked_raw),
        {"Authorization": f"Token {key}"},  # not the Bearer scheme
        bearer("ohk_unknown_secret"),
    ):
        r = await api.get("/t/whoami", headers=headers)
        assert r.status_code == 401
        assert r.json() == {"detail": "Not authenticated"}


async def test_x_org_id_requires_membership(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    bob = await users.create("bob@x.com")
    acme = await orgs.create("Acme", alice)
    beta = await orgs.create("Beta", bob)
    session = await new_session(db, settings, alice, acme)
    await db.commit()

    for org_id in (beta.id, "00000000-0000-0000-0000-000000000000"):
        r = await api.get("/t/whoami", headers={**cookie(session), "X-Org-Id": org_id})
        assert r.status_code == 403
        assert r.json() == {"detail": "Not a member of this organization"}
    # A non-member does not learn that the org is suspended.
    beta.status = "suspended"
    await db.commit()
    r = await api.get("/t/whoami", headers={**cookie(session), "X-Org-Id": beta.id})
    assert r.json() == {"detail": "Not a member of this organization"}


async def test_suspended_membership_and_user_403(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    owner = await users.create("owner@x.com")
    acme = await orgs.create("Acme", owner)
    bob = await users.create("bob@x.com")
    await orgs.add_member(acme, bob, "member")
    bob_session = await new_session(db, settings, bob, acme)
    owner_session = await new_session(db, settings, owner, acme)
    owner_key = await new_key(db, owner)
    await orgs.set_member_status(acme, bob, "suspended")
    await db.commit()

    r = await api.get("/t/whoami", headers={**cookie(bob_session), "X-Org-Id": acme.id})
    assert r.status_code == 403
    assert r.json() == {"detail": "User membership is suspended"}

    assert (await api.get("/t/whoami", headers=cookie(owner_session))).status_code == 200
    await users.set_status(owner, "suspended")
    await db.commit()
    for headers in (cookie(owner_session), bearer(owner_key)):
        r = await api.get("/t/whoami", headers=headers)
        assert r.status_code == 403
        assert r.json() == {"detail": "User is suspended"}


async def test_org_falls_back_to_first_usable_membership(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    owner = await users.create("owner@x.com")
    alice = await users.create("alice@x.com")
    acme, beta, gamma, delta = [
        await orgs.create(name, owner) for name in ("Acme", "Beta", "Gamma", "Delta")
    ]
    await orgs.add_member(acme, alice, "member")
    await orgs.add_member(beta, alice, "member")
    await orgs.add_member(gamma, alice, "admin")
    await orgs.add_member(delta, alice, "member")
    no_active_org = await new_session(db, settings, alice)
    stale_active_org = await new_session(db, settings, alice, delta)
    await orgs.set_member_status(acme, alice, "suspended")
    beta.status = "suspended"
    await orgs.remove_member(delta, alice)
    await db.commit()

    # Unusable orgs are skipped; an active org the person was removed from is ignored.
    for session in (no_active_org, stale_active_org):
        r = await api.get("/t/whoami", headers=cookie(session))
        assert r.status_code == 200
        assert (r.json()["org"], r.json()["role"]) == ("Gamma", "admin")


async def test_no_membership_resolves_without_org(api, db, settings):
    users = UserService(db)
    loner = await users.create("loner@x.com")
    root = await users.create("root@x.com", is_instance_admin=True)
    sessions = [await new_session(db, settings, user) for user in (loner, root)]
    await db.commit()

    for session in sessions:
        r = await api.get("/t/whoami", headers=cookie(session))
        assert r.status_code == 200
        assert (r.json()["org"], r.json()["role"], r.json()["permissions"]) == (None, None, [])
        r = await api.get("/t/manage-members", headers=cookie(session))
        assert r.status_code == 403
        assert r.json() == {"detail": "Missing permission: members.manage"}


async def test_route_org_id_selects_the_org(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    owner = await users.create("owner@x.com")
    alice = await users.create("alice@x.com")
    acme = await orgs.create("Acme", owner)
    beta = await orgs.create("Beta", owner)
    gamma = await orgs.create("Gamma", owner)
    await orgs.add_member(acme, alice, "member")
    await orgs.add_member(beta, alice, "admin")
    session = await new_session(db, settings, alice, acme)  # active org: only a member there
    acme_key = await new_key(db, alice, org=acme)
    await db.commit()

    r = await api.get(f"/t/orgs/{beta.id}/manage-members", headers=cookie(session))
    assert r.status_code == 200
    assert r.json() == {"org": "Beta"}
    for org, headers, detail in (
        (acme, cookie(session), "Missing permission: members.manage"),
        # The route's org wins over X-Org-Id, so a header cannot borrow Beta's admin rights.
        (acme, {**cookie(session), "X-Org-Id": beta.id}, "Missing permission: members.manage"),
        (gamma, cookie(session), "Not a member of this organization"),
        (beta, bearer(acme_key), "API key is bound to a different organization"),
    ):
        r = await api.get(f"/t/orgs/{org.id}/manage-members", headers=headers)
        assert r.status_code == 403
        assert r.json() == {"detail": detail}


async def test_identity_resolved_once_per_request(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    acme = await orgs.create("Acme", alice)
    session = await new_session(db, settings, alice, acme)
    await db.commit()

    r = await api.get("/t/twice", headers=cookie(session))
    assert r.json() == {"same": True}


async def test_optional_identity_suspended_user_returns_none(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    acme = await orgs.create("Acme", alice)
    session = await new_session(db, settings, alice, acme)
    await db.commit()
    assert (await api.get("/t/maybe", headers=cookie(session))).json() == {"user": "alice@x.com"}

    await users.set_status(alice, "suspended")
    await db.commit()
    # Pages that work signed out (sign-in, invitations) still render and can replace the cookie,
    r = await api.get("/t/maybe", headers=cookie(session))
    assert r.status_code == 200
    assert r.json() == {"user": None}
    # while routes that need the person still say why they refuse.
    r = await api.get("/t/whoami", headers=cookie(session))
    assert r.status_code == 403
    assert r.json() == {"detail": "User is suspended"}


async def test_duplicate_auth_cookies_are_not_a_session(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    mallory = await users.create("mallory@x.com")
    mine = await new_session(db, settings, alice, await orgs.create("Acme", alice))
    tossed = await new_session(db, settings, mallory, await orgs.create("Evil", mallory))
    key = await new_key(db, alice)
    await db.commit()
    both = f"openhands_auth={tossed}; openhands_auth={mine}"

    assert (await api.get("/t/whoami", headers=cookie(mine))).status_code == 200
    # A sibling subdomain can plant a second cookie of the same name: never pick one of them.
    for headers in (
        {"Cookie": both},
        [("Cookie", f"openhands_auth={mine}"), ("Cookie", f"openhands_auth={tossed}")],
    ):
        r = await api.get("/t/whoami", headers=headers)
        assert r.status_code == 401
        assert r.json() == {"detail": "Not authenticated"}
    r = await api.get("/t/whoami", headers={"Cookie": both, **bearer(key)})
    assert (r.json()["user"], r.json()["auth"]) == ("alice@x.com", "api_key")


async def test_identity_cache_is_per_route_org(app, api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    owner = await users.create("owner@x.com")
    alice = await users.create("alice@x.com")
    acme = await orgs.create("Acme", owner)
    beta = await orgs.create("Beta", owner)
    await orgs.add_member(acme, alice, "member")
    await orgs.add_member(beta, alice, "admin")
    session = await new_session(db, settings, alice, acme)
    await db.commit()

    @app.middleware("http")
    async def resolve_before_routing(request, call_next):
        # Before routing there is no {org_id}: this caches the identity in Acme.
        async with session_scope(app.state.gateway.sessionmaker) as early_db:
            assert (await optional_identity(request, early_db)).org.name == "Acme"
        return await call_next(request)

    r = await api.get(f"/t/orgs/{beta.id}/manage-members", headers=cookie(session))
    assert r.status_code == 200
    assert r.json() == {"org": "Beta"}


async def test_revoke_session_cookie_without_identity(api, db, settings):
    users, orgs = UserService(db), OrgService(db)
    alice = await users.create("alice@x.com")
    acme = await orgs.create("Acme", alice)
    session = await new_session(db, settings, alice, acme)
    other_device = await new_session(db, settings, alice, acme)
    mallory = await users.create("mallory@x.com")
    tossed = await new_session(db, settings, mallory)
    await users.set_status(alice, "suspended")
    await db.commit()

    # The person cannot be resolved, yet signing out still revokes the session.
    assert (await api.get("/t/whoami", headers=cookie(session))).status_code == 403
    r = await api.post("/t/logout", headers=cookie(session))
    assert r.json() == {"revoked": 1}
    for headers in ({}, cookie("not-a-session")):
        assert (await api.post("/t/logout", headers=headers)).json() == {"revoked": 0}

    await users.set_status(alice, "active")
    await db.commit()
    assert (await api.get("/t/whoami", headers=cookie(session))).status_code == 401
    assert (await api.get("/t/whoami", headers=cookie(other_device))).status_code == 200
    # With a planted duplicate, every session the browser presents is revoked.
    r = await api.post(
        "/t/logout", headers={"Cookie": f"openhands_auth={other_device}; openhands_auth={tossed}"}
    )
    assert r.json() == {"revoked": 2}
    for raw in (other_device, tossed):
        assert (await api.get("/t/whoami", headers=cookie(raw))).status_code == 401


async def test_allowed_origins_config_is_normalized(api, settings):
    settings.allowed_origins = ["HTTPS://Canvas.Example.com:443/app/"]
    r = await api.post("/t/form", data={}, headers={"Origin": "https://canvas.example.com"})
    assert r.status_code == 200
    r = await api.post("/t/form", data={}, headers={"Origin": ALLOWED_ORIGIN})
    assert r.status_code == 403
