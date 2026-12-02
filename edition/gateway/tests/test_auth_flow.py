import logging

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from edition_gateway.bootstrap import bootstrap
from edition_gateway.db.models import AuditEvent, OrgLlmSettings, Session
from edition_gateway.identity.api_keys import ApiKeyService
from edition_gateway.identity.clock import as_utc
from edition_gateway.identity.invitations import InvitationService
from edition_gateway.identity.orgs import OrgService
from edition_gateway.identity.sessions import SessionService
from edition_gateway.identity.users import UserService
from edition_gateway.rbac.identity import revoke_session_cookie
from edition_gateway.security.tokens import hash_token
from edition_gateway.web.pages import safe_return_to

ORIGIN = {"Origin": "http://testserver"}
LOGIN = "/api/edition/v1/auth/login"
LOGOUT = "/api/edition/v1/auth/logout"
ACCEPT = "/api/edition/v1/invitations/accept"
PASSWORD = "correct horse battery"


def cookie(raw: str) -> dict[str, str]:
    return {"Cookie": f"openhands_auth={raw}", **ORIGIN}


async def make_user(db, email="alice@x.com", password=PASSWORD):
    users = UserService(db)
    user = await users.create(email, password=password)
    org = await OrgService(db).create("Acme", user)
    await db.commit()
    return user, org


async def login_cookie(client, email="alice@x.com", password=PASSWORD) -> str:
    r = await client.post(LOGIN, json={"email": email, "password": password}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    return r.cookies["openhands_auth"]


async def test_login_sets_httponly_lax_cookie(client, db, settings):
    user, org = await make_user(db)

    r = await client.post(
        LOGIN, json={"email": "Alice@X.com", "password": PASSWORD}, headers=ORIGIN
    )

    assert r.status_code == 200
    assert r.json() == {"user_id": user.id}
    header = r.headers["set-cookie"]
    assert header.startswith("openhands_auth=")
    attrs = [a.strip().lower() for a in header.split(";")]
    assert "httponly" in attrs
    assert "samesite=lax" in attrs
    assert "path=/" in attrs
    assert f"max-age={settings.session_ttl_s}" in attrs
    assert "secure" not in attrs  # public_url is http
    assert not any(a.startswith("domain") for a in attrs)
    await db.refresh(user)
    assert user.last_login_at is not None
    session = (await db.execute(select(Session))).scalar_one()
    assert session.active_org_id == org.id
    events = (await db.execute(select(AuditEvent.action))).scalars().all()
    assert "auth.login" in events


async def test_secure_cookie_for_https_public_url(database_url, db):
    from edition_gateway.api.auth import auth_cookie_kwargs
    from edition_gateway.settings import EditionSettings

    https = EditionSettings(
        public_url="https://edition.example",
        secret_key="BwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyAhIiMkJSY=",
        database_url=database_url,
    )
    assert auth_cookie_kwargs(https)["secure"] is True


@pytest.mark.parametrize("target", ["https://evil.example", "//evil.example", "/\\evil"])
async def test_login_rejects_offsite_return_to(client, db, target):
    await make_user(db)

    r = await client.post(
        LOGIN,
        data={"email": "alice@x.com", "password": PASSWORD, "returnTo": target},
        headers=ORIGIN,
    )

    assert r.status_code == 303
    assert r.headers["location"] == "/"
    assert safe_return_to(target) == "/"


async def test_login_form_honours_relative_return_to(client, db):
    await make_user(db)

    r = await client.post(
        LOGIN,
        data={"email": "alice@x.com", "password": PASSWORD, "returnTo": "/invite/abc?x=1"},
        headers=ORIGIN,
    )

    assert r.status_code == 303
    assert r.headers["location"] == "/invite/abc?x=1"
    assert "openhands_auth=" in r.headers["set-cookie"]


async def test_login_requires_allowed_origin(client, db):
    await make_user(db)
    body = {"email": "alice@x.com", "password": PASSWORD}

    assert (await client.post(LOGIN, data=body)).status_code == 403
    r = await client.post(LOGIN, data=body, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = await client.post(LOGIN, data=body, headers={"Referer": "http://testserver/login"})
    assert r.status_code == 303


async def test_bad_login_same_message(client, db):
    user, _ = await make_user(db)
    await make_user(db, "bob@x.com")
    suspended = await UserService(db).get_by_email("bob@x.com")
    await UserService(db).set_status(suspended, "suspended")
    await db.commit()

    responses = [
        await client.post(LOGIN, json={"email": e, "password": p}, headers=ORIGIN)
        for e, p in (
            ("nobody@x.com", PASSWORD),
            ("alice@x.com", "wrong password!!"),
            ("bob@x.com", PASSWORD),
        )
    ]

    for r in responses:
        assert r.status_code == 401
        assert r.json() == {"detail": "Invalid email or password"}
        assert "set-cookie" not in r.headers
    events = (await db.execute(select(AuditEvent.action))).scalars().all()
    assert "auth.login_failed" not in events


async def test_login_form_failure_renders_page_for_browsers(client, db):
    await make_user(db)

    r = await client.post(
        LOGIN,
        data={"email": "alice@x.com", "password": "nope"},
        headers={**ORIGIN, "Accept": "text/html"},
    )

    assert r.status_code == 401
    assert "Invalid email or password" in r.text


async def test_login_page(client, settings):
    r = await client.get("/login", params={"returnTo": '"><script>x</script>'})

    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "<script>x</script>" not in r.text
    assert 'name="password"' in r.text
    assert "http://" not in r.text.replace("http://www.w3.org", "")  # no external assets
    settings.allow_password_login = False
    assert 'name="password"' not in (await client.get("/login")).text


@pytest.fixture(autouse=True)
def _whoami_route(public_app):
    from typing import Annotated

    from fastapi import Depends

    from edition_gateway.rbac.deps import current_identity

    async def whoami(identity: Annotated[object, Depends(current_identity)]) -> dict:
        return {"ok": True}

    public_app.add_api_route("/t/whoami", whoami)


async def test_logout_revokes_and_clears_site_data(client, db):
    await make_user(db)
    raw = await login_cookie(client)
    client.cookies.clear()

    r = await client.post(LOGOUT, data={"confirm": "1"}, headers=cookie(raw))

    assert r.status_code == 303
    assert r.headers["location"] == "/login"
    assert r.headers["clear-site-data"] == '"cache", "storage"'
    cleared = [a.strip().lower() for a in r.headers["set-cookie"].split(";")]
    assert cleared[0] == 'openhands_auth=""' or cleared[0] == "openhands_auth="
    assert "max-age=0" in cleared
    assert {"httponly", "samesite=lax", "path=/"} <= set(cleared)
    session = (await db.execute(select(Session))).scalar_one()
    await db.refresh(session)
    assert session.revoked_at is not None
    events = (await db.execute(select(AuditEvent.action))).scalars().all()
    assert "auth.logout" in events
    me = await client.get("/t/whoami", headers={"Cookie": f"openhands_auth={raw}"})
    assert me.status_code == 401


async def test_logout_json_returns_204_and_needs_origin(client, db):
    await make_user(db)
    raw = await login_cookie(client)
    client.cookies.clear()

    assert (
        await client.post(LOGOUT, json={}, headers={"Cookie": f"openhands_auth={raw}"})
    ).status_code == 403
    r = await client.post(LOGOUT, json={}, headers=cookie(raw))

    assert r.status_code == 204
    assert r.headers["clear-site-data"] == '"cache", "storage"'


async def test_get_logout_does_not_revoke(client, db):
    await make_user(db)
    raw = await login_cookie(client)
    client.cookies.clear()

    r = await client.get("/logout", headers={"Cookie": f"openhands_auth={raw}"})

    assert r.status_code == 200
    assert f'action="{LOGOUT}"' in r.text
    assert "set-cookie" not in r.headers
    session = (await db.execute(select(Session))).scalar_one()
    assert session.revoked_at is None


async def test_logout_works_for_expired_session_and_suspended_user(client, db, settings):
    user, org = await make_user(db)
    sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
    session, raw = await sessions.create(user, org.id, None)
    session.expires_at = session.expires_at.replace(year=2000)
    await UserService(db).set_status(user, "suspended")
    await db.commit()

    r = await client.post(LOGOUT, data={"confirm": "1"}, headers=cookie(raw))

    assert r.status_code == 303
    await db.refresh(session)
    assert session.revoked_at is not None


async def test_revoke_session_cookie_is_bounded_and_does_not_touch_last_seen(db, settings):
    user, org = await make_user(db)
    sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
    made = [await sessions.create(user, org.id, None) for _ in range(7)]
    await db.commit()
    before = {s.id: s.last_seen_at for s, _ in made}

    class Req:
        class headers:
            @staticmethod
            def getlist(name):
                return [
                    "; ".join(f"openhands_auth={raw}" for _, raw in made)
                    + "; openhands_auth="
                    + made[0][1]
                ]

    revoked = await revoke_session_cookie(Req, db, settings)  # type: ignore[arg-type]

    assert len(revoked) == 5
    assert {s.id for s in revoked} == {s.id for s, _ in made[:5]}
    for s, _ in made:
        await db.refresh(s)
        assert as_utc(s.last_seen_at) == as_utc(before[s.id])
    assert made[5][0].revoked_at is None and made[6][0].revoked_at is None
    assert hash_token(made[0][1]) == made[0][0].token_hash


async def test_bootstrap_once_and_setup_link(db, settings, caplog):
    settings.bootstrap_admin_email = "Admin@Example.com"
    log = logging.getLogger("edition.bootstrap")

    with caplog.at_level(logging.INFO, logger="edition.bootstrap"):
        await bootstrap(db, settings, log)
        await db.commit()
        await bootstrap(db, settings, log)
        await db.commit()

    users = UserService(db)
    admin = await users.get_by_email("admin@example.com")
    assert admin is not None and admin.is_instance_admin and admin.password_hash is None
    assert await users.count_instance_admins() == 1
    orgs = await OrgService(db).list_for_user(admin)
    assert [o.name for o in orgs] == ["Default"]
    lines = [r.getMessage() for r in caplog.records if "setup link" in r.getMessage()]
    assert len(lines) == 1
    prefix = "Edition setup link: http://testserver/invite/"
    assert lines[0].startswith(prefix)
    token = lines[0].removeprefix(prefix)
    inv = await InvitationService(db).get_valid(token)
    assert inv is not None and inv.email == "admin@example.com" and inv.role == "owner"


async def test_bootstrap_with_password_logs_no_link(client, db, settings, caplog):
    settings.bootstrap_admin_email = "admin@example.com"
    settings.bootstrap_admin_password = SecretStr("a-long-admin-password")

    with caplog.at_level(logging.INFO):
        await bootstrap(db, settings, logging.getLogger("edition.bootstrap"))
        await db.commit()

    assert "setup link" not in caplog.text
    assert "a-long-admin-password" not in caplog.text
    await login_cookie(client, "admin@example.com", "a-long-admin-password")


async def test_bootstrap_creates_default_llm_row(db, settings):
    settings.bootstrap_admin_email = "admin@example.com"
    settings.default_llm_provider = "openai"
    settings.default_llm_model = "gpt-x"
    settings.default_llm_base_url = "https://llm.example/v1"
    settings.default_llm_api_key = SecretStr("sk-secret-value")

    await bootstrap(db, settings, logging.getLogger("edition.bootstrap"))
    await db.commit()

    row = (await db.execute(select(OrgLlmSettings))).scalar_one()
    assert (row.provider, row.model, row.base_url) == ("openai", "gpt-x", "https://llm.example/v1")
    assert row.api_key_enc and "sk-secret-value" not in row.api_key_enc
    from edition_gateway.security.crypto import Crypto

    assert Crypto(settings.secret_key_bytes()).decrypt(row.api_key_enc) == "sk-secret-value"


async def test_bootstrap_lifespan_runs_on_public_app(settings):
    from edition_gateway.app import create_public_app

    settings.bootstrap_admin_email = "admin@example.com"
    app = create_public_app(settings)
    async with app.router.lifespan_context(app):
        from edition_gateway.db.session import session_scope

        async with session_scope(app.state.gateway.sessionmaker) as db:
            assert await UserService(db).count_instance_admins() == 1


async def test_invite_accept_new_user_sets_password_and_membership(client, db):
    owner, org = await make_user(db)
    inv, raw = await InvitationService(db).create(org, "New@X.com", "member", owner)
    await db.commit()

    page = await client.get(f"/invite/{raw}")
    assert page.status_code == 200
    assert 'name="password"' in page.text and "new@x.com" in page.text

    r = await client.post(
        ACCEPT,
        data={"token": raw, "password": "a-brand-new-password", "display_name": "Newbie"},
        headers=ORIGIN,
    )

    assert r.status_code == 303 and r.headers["location"] == "/"
    assert "openhands_auth=" in r.headers["set-cookie"]
    user = await UserService(db).get_by_email("new@x.com")
    assert user.display_name == "Newbie"
    assert await UserService(db).authenticate_password("new@x.com", "a-brand-new-password")
    member = await OrgService(db).membership(org.id, user.id)
    assert member is not None and member.role == "member"
    session = (await db.execute(select(Session).where(Session.user_id == user.id))).scalar_one()
    assert session.active_org_id == org.id
    assert await InvitationService(db).get_valid(raw) is None


async def test_invite_accept_rejects_short_password_without_side_effects(client, db):
    owner, org = await make_user(db)
    _, raw = await InvitationService(db).create(org, "new@x.com", "member", owner)
    await db.commit()

    r = await client.post(ACCEPT, json={"token": raw, "password": "short"}, headers=ORIGIN)

    assert r.status_code == 422
    assert await UserService(db).get_by_email("new@x.com") is None
    assert await InvitationService(db).get_valid(raw) is not None


async def test_invite_unknown_token_is_404(client):
    assert (await client.get("/invite/nope")).status_code == 404
    r = await client.post(ACCEPT, json={"token": "nope", "password": "x" * 14}, headers=ORIGIN)
    assert r.status_code == 404


async def test_signed_in_user_accepts_second_org_invite_via_form(client, db):
    alice, _ = await make_user(db)
    bob = await UserService(db).create("bob@x.com", password=PASSWORD)
    other = await OrgService(db).create("Other", bob)
    _, raw = await InvitationService(db).create(other, "alice@x.com", "admin", bob)
    await db.commit()

    anon = await client.get(f"/invite/{raw}")
    assert f"/login?returnTo=/invite/{raw}" in anon.text
    r = await client.post(ACCEPT, data={"token": raw}, headers=ORIGIN)
    assert r.status_code == 401
    assert await OrgService(db).membership(other.id, alice.id) is None

    cookie_raw = await login_cookie(client)
    client.cookies.clear()
    r = await client.post(ACCEPT, data={"token": raw}, headers=cookie(cookie_raw))

    assert r.status_code == 303 and r.headers["location"] == "/"
    member = await OrgService(db).membership(other.id, alice.id)
    assert member is not None and member.role == "admin"
    session = (
        await db.execute(select(Session).where(Session.token_hash == hash_token(cookie_raw)))
    ).scalar_one()
    await db.refresh(session)
    assert session.active_org_id == other.id
    assert "set-cookie" not in r.headers  # same session continues


@pytest.mark.parametrize("bound", [True, False])
async def test_api_key_cannot_accept_invite_or_see_confirm_page(client, db, bound):
    alice, own = await make_user(db)
    bob = await UserService(db).create("bob@x.com", password=PASSWORD)
    other = await OrgService(db).create("Other", bob)
    _, raw = await InvitationService(db).create(other, "alice@x.com", "admin", bob)
    _, key = await ApiKeyService(db).create(alice, "k", org_id=own.id if bound else None)
    await db.commit()
    bearer = {"Authorization": f"Bearer {key}"}

    page = await client.get(f"/invite/{raw}", headers=bearer)
    r = await client.post(ACCEPT, json={"token": raw}, headers=bearer)
    form = await client.post(ACCEPT, data={"token": raw}, headers=bearer)

    assert 'value="confirm"' not in page.text and "Accept invitation" not in page.text
    for response in (r, form):
        assert response.status_code == 403
        assert "set-cookie" not in response.headers
    assert r.json() == {"detail": "API keys cannot accept invitations"}
    assert await OrgService(db).membership(other.id, alice.id) is None
    assert (await db.execute(select(Session))).first() is None
    cookie_raw = await login_cookie(client)
    client.cookies.clear()
    ok = await client.post(ACCEPT, data={"token": raw}, headers=cookie(cookie_raw))
    assert ok.status_code == 303


async def test_wrong_signed_in_user_cannot_accept_invite(client, db):
    alice, _ = await make_user(db)
    bob = await UserService(db).create("bob@x.com", password=PASSWORD)
    other = await OrgService(db).create("Other", bob)
    _, raw = await InvitationService(db).create(other, "carol@x.com", "member", bob)
    await UserService(db).create("carol@x.com", password=PASSWORD)
    await db.commit()
    cookie_raw = await login_cookie(client)
    client.cookies.clear()

    r = await client.post(ACCEPT, data={"token": raw}, headers=cookie(cookie_raw))

    assert r.status_code == 401


async def test_invite_sets_password_for_passwordless_admin(client, db, settings, caplog):
    settings.bootstrap_admin_email = "admin@example.com"
    with caplog.at_level(logging.INFO):
        await bootstrap(db, settings, logging.getLogger("edition.bootstrap"))
        await db.commit()
    token = caplog.text.split("/invite/")[1].split()[0]

    page = await client.get(f"/invite/{token}")
    assert "Set your password" in page.text
    r = await client.post(
        ACCEPT, json={"token": token, "password": "the-admin-password!"}, headers=ORIGIN
    )

    assert r.status_code == 200
    assert "openhands_auth=" in r.headers["set-cookie"]
    await login_cookie(client, "admin@example.com", "the-admin-password!")


async def test_invite_cannot_reset_password_of_existing_account(client, db):
    alice, _ = await make_user(db)
    bob = await UserService(db).create("bob@x.com", password=PASSWORD)
    other = await OrgService(db).create("Other", bob)
    _, raw = await InvitationService(db).create(other, "alice@x.com", "member", bob)
    await db.commit()

    r = await client.post(
        ACCEPT, json={"token": raw, "password": "attacker-chosen-pw"}, headers=ORIGIN
    )

    assert r.status_code == 401
    assert not await UserService(db).authenticate_password("alice@x.com", "attacker-chosen-pw")


async def test_login_runs_one_password_verify_on_every_failure_path(client, db, monkeypatch):
    from edition_gateway.api import auth as auth_module

    await make_user(db)
    suspended = await UserService(db).create("sus@x.com", password=PASSWORD)
    await UserService(db).set_status(suspended, "suspended")
    await UserService(db).create("nopw@x.com")
    await db.commit()
    calls = []
    real = auth_module.verify_password
    monkeypatch.setattr(auth_module, "verify_password", lambda p, h: calls.append(h) or real(p, h))

    for email, password in (
        ("nobody@x.com", PASSWORD),
        ("sus@x.com", PASSWORD),
        ("nopw@x.com", PASSWORD),
        ("alice@x.com", "wrong password!!"),
    ):
        calls.clear()
        r = await client.post(LOGIN, json={"email": email, "password": password}, headers=ORIGIN)
        assert r.status_code == 401
        assert len(calls) == 1, email


async def test_other_orgs_invite_cannot_set_bootstrap_admin_password(client, db, settings, caplog):
    settings.bootstrap_admin_email = "admin@example.com"
    with caplog.at_level(logging.INFO):
        await bootstrap(db, settings, logging.getLogger("edition.bootstrap"))
        await db.commit()
    admin = await UserService(db).get_by_email("admin@example.com")
    mallory = await UserService(db).create("mallory@x.com", password=PASSWORD)
    org_b = await OrgService(db).create("B", mallory)
    _, raw = await InvitationService(db).create(org_b, "admin@example.com", "member", mallory)
    await db.commit()

    page = await client.get(f"/invite/{raw}")
    r = await client.post(
        ACCEPT, json={"token": raw, "password": "attacker-chosen-pw"}, headers=ORIGIN
    )

    assert "Set your password" not in page.text
    assert r.status_code == 401
    await db.refresh(admin)
    assert admin.password_hash is None
    assert await OrgService(db).membership(org_b.id, admin.id) is None


async def test_bootstrap_reissues_setup_link_only_when_none_is_open(db, settings, caplog):
    from datetime import timedelta

    from edition_gateway.db.models import Invitation
    from edition_gateway.identity import clock

    settings.bootstrap_admin_email = "admin@example.com"
    log = logging.getLogger("edition.bootstrap")

    async def run() -> int:
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="edition.bootstrap"):
            await bootstrap(db, settings, log)
            await db.commit()
        return caplog.text.count("Edition setup link:")

    assert await run() == 1
    assert await run() == 0  # a valid link exists: no duplicates across restarts
    first = (await db.execute(select(Invitation))).scalar_one()
    first.expires_at = clock.utcnow() - timedelta(days=1)
    await db.commit()
    assert await run() == 1  # expired: a fresh link
    assert await run() == 0
    assert len(await InvitationService(db).list_open(first.org_id)) == 1


async def test_bootstrap_does_not_reissue_once_admin_has_signed_in(db, settings, caplog):
    settings.bootstrap_admin_email = "admin@example.com"
    settings.bootstrap_admin_password = SecretStr("a-long-admin-password")
    await bootstrap(db, settings, logging.getLogger("edition.bootstrap"))
    await db.commit()
    with caplog.at_level(logging.INFO):
        await bootstrap(db, settings, logging.getLogger("edition.bootstrap"))
    assert "setup link" not in caplog.text
