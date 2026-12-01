from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from edition_gateway.db.models import AuditEvent, Conversation, Workspace
from edition_gateway.identity import clock
from edition_gateway.identity.api_keys import ApiKeyService
from edition_gateway.identity.audit import AuditLog
from edition_gateway.identity.invitations import (
    InvitationError,
    InvitationService,
)
from edition_gateway.identity.orgs import AlreadyMemberError, LastOwnerError, OrgService
from edition_gateway.identity.sessions import SessionService
from edition_gateway.identity.users import DuplicateEmailError, UserService, normalize_email

T0 = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def now(monkeypatch):
    state = {"t": T0}
    monkeypatch.setattr(clock, "utcnow", lambda: state["t"])

    def advance(**kw):
        state["t"] = state["t"] + timedelta(**kw)

    return advance


async def test_email_normalization_single_user(db):
    users = UserService(db)
    assert normalize_email("  Alice@Example.COM ") == "alice@example.com"
    u = await users.create("  Alice@Example.COM ", password="pw-12345678")
    assert u.email == "alice@example.com"
    with pytest.raises(DuplicateEmailError):
        await users.create("alice@EXAMPLE.com")
    assert (await users.get_by_email("ALICE@example.com")).id == u.id
    assert await users.authenticate_password("Alice@example.com", "pw-12345678")
    assert await users.authenticate_password("alice@example.com", "wrong") is None
    assert await users.authenticate_password("nobody@example.com", "x") is None


async def test_user_suspended_cannot_authenticate_and_admin_count(db):
    users = UserService(db)
    u = await users.create("a@x.com", password="pw-12345678", is_instance_admin=True)
    assert await users.count_instance_admins() == 1
    await users.set_status(u, "suspended")
    assert await users.authenticate_password("a@x.com", "pw-12345678") is None
    await users.set_status(u, "active")
    await users.set_password(u, "new-password-1")
    assert await users.authenticate_password("a@x.com", "new-password-1")


async def test_org_create_owner_and_unique_slug(db):
    users, orgs = UserService(db), OrgService(db)
    owner = await users.create("o@x.com")
    a = await orgs.create("Acme  Corp!", owner)
    b = await orgs.create("Acme Corp", owner)
    assert a.slug == "acme-corp"
    assert b.slug == "acme-corp-2"
    assert a.settings == {
        "allow_sharing": True,
        "allow_public_links": False,
        "allow_personal_llm_keys": True,
        "allow_sudo": True,
    }
    m = await orgs.membership(a.id, owner.id)
    assert m.role == "owner" and m.status == "active"
    assert {o.id for o in await orgs.list_for_user(owner)} == {a.id, b.id}
    await orgs.update_settings(a, allow_public_links=True)
    assert (await orgs.get(a.id)).settings["allow_public_links"] is True
    assert a.settings["allow_sharing"] is True
    with pytest.raises(ValueError):
        await orgs.update_settings(a, bogus=True)


async def test_last_owner_guard_remove_and_demote(db):
    users, orgs = UserService(db), OrgService(db)
    o1 = await users.create("o1@x.com")
    o2 = await users.create("o2@x.com")
    org = await orgs.create("Org", o1)
    with pytest.raises(LastOwnerError):
        await orgs.set_role(org, o1, "member")
    with pytest.raises(LastOwnerError):
        await orgs.remove_member(org, o1)
    with pytest.raises(LastOwnerError):
        await orgs.set_member_status(org, o1, "suspended")
    await orgs.add_member(org, o2, "owner")
    assert await orgs.count_active_owners(org.id) == 2
    await orgs.set_role(org, o1, "admin")
    with pytest.raises(LastOwnerError):
        await orgs.remove_member(org, o2)
    with pytest.raises(ValueError):
        await orgs.set_role(org, o1, "superuser")
    await orgs.remove_member(org, o1)
    assert await orgs.membership(org.id, o1.id) is None


async def test_invitation_accept_email_bound_and_idempotent(db, now):
    users, orgs, invites = UserService(db), OrgService(db), InvitationService(db)
    owner = await users.create("o@x.com")
    org = await orgs.create("Org", owner)
    inv, raw = await invites.create(org, " New@X.com ", "member", owner)
    assert inv.email == "new@x.com"
    assert inv.token_hash != raw
    assert (await invites.get_valid(raw)).id == inv.id
    assert await invites.get_valid("garbage") is None
    assert [i.id for i in await invites.list_open(org.id)] == [inv.id]

    stranger = await users.create("stranger@x.com")
    with pytest.raises(InvitationError):
        await invites.accept(raw, stranger)

    invitee = await users.create("NEW@x.com")
    m1 = await invites.accept(raw, invitee)
    m2 = await invites.accept(raw, invitee)
    assert m1.user_id == m2.user_id == invitee.id and m1.role == "member"
    assert await invites.list_open(org.id) == []

    inv2, raw2 = await invites.create(org, "late@x.com", "admin", owner)
    late = await users.create("late@x.com")
    now(days=30)
    with pytest.raises(InvitationError):
        await invites.accept(raw2, late)
    assert await invites.get_valid(raw2) is None

    inv3, raw3 = await invites.create(org, "rev@x.com", "member", owner)
    await invites.revoke(inv3)
    rev = await users.create("rev@x.com")
    with pytest.raises(InvitationError):
        await invites.accept(raw3, rev)


async def test_api_key_user_wide_and_org_bound_expiry_revocation(db, now):
    users, orgs, keys = UserService(db), OrgService(db), ApiKeyService(db)
    u = await users.create("u@x.com")
    org = await orgs.create("Org", u)
    wide, raw_wide = await keys.create(u, "wide")
    bound, raw_bound = await keys.create(u, "bound", org_id=org.id)
    exp, raw_exp = await keys.create(u, "exp", expires_at=T0 + timedelta(hours=1))
    assert wide.org_id is None and bound.org_id == org.id
    assert raw_wide.startswith("ohk_") and wide.secret_hash not in raw_wide

    k = await keys.authenticate(raw_wide)
    assert k.id == wide.id and k.last_used_at is not None
    assert (await keys.authenticate(raw_bound)).org_id == org.id
    assert await keys.authenticate(raw_wide + "x") is None
    assert await keys.authenticate("ohk_nope_nope") is None
    assert await keys.authenticate("nonsense") is None

    assert await keys.authenticate(raw_exp) is not None
    now(hours=2)
    assert await keys.authenticate(raw_exp) is None

    await keys.revoke(wide)
    assert await keys.authenticate(raw_wide) is None
    assert {k.id for k in await keys.list_for_user(u)} >= {bound.id}

    suspended = await users.create("s@x.com")
    _, raw_s = await keys.create(suspended, "s")
    await users.set_status(suspended, "suspended")
    assert await keys.authenticate(raw_s) is None


async def test_session_idle_and_absolute_expiry(db, now, settings):
    users, orgs, sessions = (
        UserService(db),
        OrgService(db),
        SessionService(db, settings.session_ttl_s, settings.session_idle_s),
    )
    u = await users.create("u@x.com")
    org = await orgs.create("Org", u)
    s, raw = await sessions.create(u, None, "pytest")
    assert s.token_hash != raw and s.user_agent == "pytest"

    # sliding: activity within the idle window keeps the session alive past the idle TTL
    for _ in range(4):
        now(hours=20)  # < 1 day idle each time
        assert await sessions.authenticate(raw) is not None
    now(days=1, minutes=1)  # idle > 1 day
    assert await sessions.authenticate(raw) is None

    s2, raw2 = await sessions.create(u, org.id, None)
    for _ in range(6):  # stay active (< 1 day idle), still within the 7-day absolute limit
        now(hours=23)
        assert await sessions.authenticate(raw2) is not None
    for _ in range(3):  # crossing 7 days absolute ends it despite activity
        now(hours=23)
        got = await sessions.authenticate(raw2)
    assert got is None

    s3, raw3 = await sessions.create(u, None, None)
    await sessions.set_active_org(s3, org.id)
    assert (await sessions.authenticate(raw3)).active_org_id == org.id
    await sessions.revoke(s3)
    assert await sessions.authenticate(raw3) is None
    assert await sessions.authenticate("unknown") is None


async def test_suspended_user_credentials_only_on_request_and_untouched(db, now, settings):
    users, keys = UserService(db), ApiKeyService(db)
    sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
    u = await users.create("u@x.com")
    session, raw_session = await sessions.create(u, None, None)
    key, raw_key = await keys.create(u, "k")
    await users.set_status(u, "suspended")
    now(hours=1)

    assert await sessions.authenticate(raw_session) is None
    assert await keys.authenticate(raw_key) is None
    # Returned on request so the caller can say why it refuses them, but a suspended
    # user's attempts neither extend the session nor count as key use.
    assert await sessions.authenticate(raw_session, allow_suspended_user=True) is session
    assert await keys.authenticate(raw_key, allow_suspended_user=True) is key
    assert session.last_seen_at == T0
    assert key.last_used_at is None


async def test_audit_record_persists(db):
    users = UserService(db)
    u = await users.create("u@x.com")
    await AuditLog.record(
        db,
        actor=u,
        org_id=None,
        action="user.login",
        target_type="user",
        target_id=u.id,
        details={"method": "password"},
        ip="10.0.0.1",
    )
    await AuditLog.record(
        db, actor=None, org_id="o1", action="system.boot", target_type=None, target_id=None
    )
    await db.commit()
    from sqlalchemy import select

    rows = (await db.execute(select(AuditEvent).order_by(AuditEvent.at))).scalars().all()
    assert [r.action for r in rows] == ["user.login", "system.boot"]
    assert rows[0].actor_user_id == u.id and rows[0].details == {"method": "password"}
    assert rows[1].actor_user_id is None


async def _workspace(db, user, org):
    ws = Workspace(user_id=user.id, org_id=org.id)
    db.add(ws)
    await db.flush()
    return ws


async def test_workspace_unique_per_user_org(db):
    users, orgs = UserService(db), OrgService(db)
    u = await users.create("u@x.com")
    org = await orgs.create("Org", u)
    ws = await _workspace(db, u, org)
    assert ws.status == "stopped"
    with pytest.raises(IntegrityError):
        async with db.begin_nested():
            await _workspace(db, u, org)


async def test_conversation_pk_is_workspace_scoped(db):
    users, orgs = UserService(db), OrgService(db)
    u1, u2 = await users.create("u1@x.com"), await users.create("u2@x.com")
    org = await orgs.create("Org", u1)
    w1, w2 = await _workspace(db, u1, org), await _workspace(db, u2, org)
    db.add_all(
        [
            Conversation(workspace_id=w1.id, id="c1", user_id=u1.id, org_id=org.id, title="a"),
            Conversation(workspace_id=w2.id, id="c1", user_id=u2.id, org_id=org.id, title="b"),
        ]
    )
    await db.flush()
    assert await db.get(Conversation, (w1.id, "c1")) is not None
    assert (await db.get(Conversation, (w2.id, "c1"))).title == "b"


async def test_add_member_existing_is_rejected_not_overwritten(db):
    users, orgs = UserService(db), OrgService(db)
    owner = await users.create("o@x.com")
    org = await orgs.create("Org", owner)
    with pytest.raises(AlreadyMemberError):
        await orgs.add_member(org, owner, "member")
    assert (await orgs.membership(org.id, owner.id)).role == "owner"


async def test_suspended_owner_does_not_count_as_active(db):
    users, orgs = UserService(db), OrgService(db)
    a, b = await users.create("a@x.com"), await users.create("b@x.com")
    org = await orgs.create("Org", a)
    await orgs.add_member(org, b, "owner")
    await orgs.set_member_status(org, b, "suspended")
    assert await orgs.count_active_owners(org.id) == 1
    with pytest.raises(LastOwnerError):
        await orgs.set_role(org, a, "admin")
    with pytest.raises(LastOwnerError):
        await orgs.remove_member(org, a)
    with pytest.raises(LastOwnerError):
        await orgs.set_member_status(org, a, "suspended")


async def test_migration_matches_models(tmp_path):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy.ext.asyncio import create_async_engine

    from edition_gateway.db import models  # noqa: F401
    from edition_gateway.db.base import Base
    from edition_gateway.db.migrate import run_migrations_async

    url = f"sqlite+aiosqlite:///{tmp_path / 'drift.db'}"
    await run_migrations_async(url)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            diff = await conn.run_sync(
                lambda sc: compare_metadata(MigrationContext.configure(sc), Base.metadata)
            )
    finally:
        await engine.dispose()
    assert diff == []
