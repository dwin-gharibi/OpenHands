"""Edition admin API: /api/edition/v1 (me, orgs, members, invitations, API keys, audit, LLM)."""

import pytest
from sqlalchemy import select

from edition_gateway.db.models import (
    ApiKey,
    AuditEvent,
    Conversation,
    Invitation,
    Org,
    OrgLlmSettings,
    OrgMember,
    Session,
    Workspace,
)
from edition_gateway.identity.api_keys import ApiKeyService
from edition_gateway.identity.orgs import OrgService
from edition_gateway.identity.sessions import SessionService
from edition_gateway.identity.users import UserService

V1 = "/api/edition/v1"
WRITE = {"Origin": "http://testserver", "X-Requested-With": "test"}


async def make_user(db, email, *, admin=False):
    return await UserService(db).create(
        email, password="correct horse battery", is_instance_admin=admin
    )


async def login(db, settings, user, org=None):
    sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
    _, raw = await sessions.create(user, org.id if org else None, "pytest")
    await db.commit()
    return {"Cookie": f"openhands_auth={raw}", **WRITE}


class World:
    """Plain attribute bag: owner/admin/member of one org, plus an instance admin."""


@pytest.fixture
async def world(db, settings):
    w = World()
    w.owner = await make_user(db, "owner@x.com")
    w.org = await OrgService(db).create("Acme", w.owner)
    w.admin = await make_user(db, "admin@x.com")
    w.member = await make_user(db, "member@x.com")
    orgs = OrgService(db)
    await orgs.add_member(w.org, w.admin, "admin")
    await orgs.add_member(w.org, w.member, "member")
    w.root = await make_user(db, "root@x.com", admin=True)
    await db.commit()
    w.h_owner = await login(db, settings, w.owner, w.org)
    w.h_admin = await login(db, settings, w.admin, w.org)
    w.h_member = await login(db, settings, w.member, w.org)
    w.h_root = await login(db, settings, w.root)
    return w


def org_url(w, suffix=""):
    return f"{V1}/orgs/{w.org.id}{suffix}"


async def audit_actions(db):
    return list((await db.execute(select(AuditEvent.action))).scalars())


async def test_capabilities_public(client, settings):
    r = await client.get(f"{V1}/capabilities")

    assert r.status_code == 200
    from importlib.metadata import version

    assert r.json() == {
        "edition": "multi-user",
        "version": version("edition-gateway"),
        "features": {
            "teams": False,
            "sso": False,
            "budgets": False,
            "sharing": False,
            "bots": False,
        },
        "auth": {"password": True, "sso_providers": []},
    }


async def test_me_requires_auth(client):
    assert (await client.get(f"{V1}/me")).status_code == 401


async def test_me_shape(client, world):
    r = await client.get(f"{V1}/me", headers=world.h_admin)

    body = r.json()
    assert body["user"] == {
        "id": world.admin.id,
        "email": "admin@x.com",
        "display_name": None,
        "is_instance_admin": False,
    }
    assert body["active_org"]["id"] == world.org.id
    assert body["active_org"]["role"] == "admin"
    assert "members.manage" in body["active_org"]["permissions"]
    assert "org.delete" not in body["active_org"]["permissions"]
    assert body["orgs"] == [{"id": world.org.id, "name": "Acme", "role": "admin"}]


async def test_me_reports_resolved_org_when_stored_org_suspended(client, db, settings, world):
    other = await OrgService(db).create("Other", world.member)
    await db.commit()
    headers = await login(db, settings, world.member, world.org)
    world.org.status = "suspended"
    await db.commit()

    body = (await client.get(f"{V1}/me", headers=headers)).json()

    assert body["active_org"]["id"] == other.id


async def test_me_active_org_null_without_orgs(client, db, settings):
    lonely = await make_user(db, "lonely@x.com")
    headers = await login(db, settings, lonely)

    body = (await client.get(f"{V1}/me", headers=headers)).json()

    assert body["active_org"] is None
    assert body["orgs"] == []


async def test_active_org_switch_changes_me(client, db, settings, world):
    other = await OrgService(db).create("Other", world.member)
    await db.commit()

    r = await client.post(
        f"{V1}/session/active-org", json={"org_id": other.id}, headers=world.h_member
    )

    assert r.status_code == 204
    me = (await client.get(f"{V1}/me", headers=world.h_member)).json()
    assert me["active_org"]["id"] == other.id
    assert me["active_org"]["role"] == "owner"


async def test_active_org_switch_requires_membership(client, db, world):
    stranger_org = await OrgService(db).create("Stranger", world.owner)
    await db.commit()

    r = await client.post(
        f"{V1}/session/active-org", json={"org_id": stranger_org.id}, headers=world.h_member
    )

    assert r.status_code == 403


async def test_active_org_switch_away_from_suspended_org(client, db, settings, world):
    other = await OrgService(db).create("Other", world.member)
    world.org.status = "suspended"
    await db.commit()

    r = await client.post(
        f"{V1}/session/active-org", json={"org_id": other.id}, headers=world.h_member
    )

    assert r.status_code == 204


async def test_list_orgs_member_vs_instance_admin(client, db, world):
    await OrgService(db).create("Hidden", world.owner)
    await db.commit()

    mine = (await client.get(f"{V1}/orgs", headers=world.h_member)).json()["items"]
    everything = (await client.get(f"{V1}/orgs", headers=world.h_root)).json()["items"]

    assert [o["name"] for o in mine] == ["Acme"]
    assert mine[0]["role"] == "member"
    assert {o["name"] for o in everything} == {"Acme", "Hidden"}


async def test_create_org_instance_admin_only(client, db, world):
    denied = await client.post(f"{V1}/orgs", json={"name": "New"}, headers=world.h_owner)
    created = await client.post(f"{V1}/orgs", json={"name": "New"}, headers=world.h_root)

    assert denied.status_code == 403
    assert created.status_code == 201
    assert created.json()["name"] == "New"
    assert "org.created" in await audit_actions(db)


async def test_get_patch_org(client, db, world):
    got = await client.get(org_url(world), headers=world.h_member)
    patched = await client.patch(
        org_url(world),
        json={"name": "Acme 2", "settings": {"allow_sudo": False}},
        headers=world.h_admin,
    )
    denied = await client.patch(org_url(world), json={"name": "x"}, headers=world.h_member)

    assert got.status_code == 200 and got.json()["name"] == "Acme"
    assert patched.status_code == 200
    assert patched.json()["name"] == "Acme 2"
    assert patched.json()["settings"]["allow_sudo"] is False
    assert denied.status_code == 403
    assert "org.updated" in await audit_actions(db)


@pytest.mark.parametrize("settings_body", [{"bogus": True}, {"allow_sudo": "yes"}])
async def test_patch_org_rejects_unknown_or_non_boolean_settings(client, world, settings_body):
    r = await client.patch(org_url(world), json={"settings": settings_body}, headers=world.h_admin)

    assert r.status_code == 422


async def test_delete_org_cascades(client, db, world):
    org_id = world.org.id
    seeded = [
        await client.put(
            org_url(world, "/llm-default"),
            json={"provider": "openai", "model": "m", "api_key": "sk-1"},
            headers=world.h_owner,
        ),
        await client.post(
            org_url(world, "/invitations"), json={"email": "n@x.com"}, headers=world.h_owner
        ),
        await client.post(
            f"{V1}/api-keys", json={"name": "k", "org_id": org_id}, headers=world.h_member
        ),
    ]
    assert [r.status_code for r in seeded] == [200, 201, 201]
    ws = Workspace(user_id=world.member.id, org_id=org_id)
    db.add(ws)
    await db.flush()
    db.add(Conversation(workspace_id=ws.id, id="c1", user_id=world.member.id, org_id=org_id))
    await db.commit()
    session_id = (
        await db.execute(select(Session.id).where(Session.user_id == world.member.id))
    ).scalar_one()
    scoped = (
        (Org, Org.id),
        (OrgLlmSettings, OrgLlmSettings.org_id),
        (OrgMember, OrgMember.org_id),
        (Invitation, Invitation.org_id),
        (ApiKey, ApiKey.org_id),
        (Workspace, Workspace.org_id),
        (Conversation, Conversation.org_id),
    )
    for model, column in scoped:
        assert (await db.execute(select(model).where(column == org_id))).first(), model
    assert (
        await db.execute(select(Session.active_org_id).where(Session.id == session_id))
    ).scalar_one() == org_id
    denied = await client.delete(org_url(world), headers=world.h_admin)

    r = await client.delete(org_url(world), headers=world.h_owner)

    assert denied.status_code == 403
    assert r.status_code == 204
    db.expire_all()
    for model, column in scoped:
        assert (await db.execute(select(model).where(column == org_id))).first() is None, model
    assert (
        await db.execute(select(Session.active_org_id).where(Session.id == session_id))
    ).scalar_one() is None
    assert "org.deleted" in await audit_actions(db)


async def test_members_list_search_and_pagination(client, world):
    r = await client.get(org_url(world, "/members?limit=2"), headers=world.h_member)
    page = r.json()
    rest = (
        await client.get(
            org_url(world, f"/members?limit=2&cursor={page['next_cursor']}"), headers=world.h_member
        )
    ).json()
    found = (
        await client.get(org_url(world, "/members?query=MEMBER"), headers=world.h_member)
    ).json()

    assert [m["email"] for m in page["items"]] == ["admin@x.com", "member@x.com"]
    assert set(page["items"][0]) == {
        "user_id",
        "email",
        "display_name",
        "role",
        "status",
        "managed_by_sso",
    }
    assert [m["email"] for m in rest["items"]] == ["owner@x.com"]
    assert rest["next_cursor"] is None
    assert [m["email"] for m in found["items"]] == ["member@x.com"]


async def test_members_limit_bounds(client, world):
    assert (
        await client.get(org_url(world, "/members?limit=201"), headers=world.h_member)
    ).status_code == 422
    bad = await client.get(org_url(world, "/members?cursor=%25%25"), headers=world.h_member)
    assert bad.status_code == 400


async def test_admin_changes_member_role(client, db, world):
    r = await client.patch(
        org_url(world, f"/members/{world.member.id}"), json={"role": "admin"}, headers=world.h_admin
    )

    assert r.status_code == 200
    assert r.json()["role"] == "admin"


async def test_audit_written_for_role_change(client, db, world):
    await client.patch(
        org_url(world, f"/members/{world.member.id}"), json={"role": "admin"}, headers=world.h_admin
    )

    event = (
        await db.execute(select(AuditEvent).where(AuditEvent.action == "member.role_changed"))
    ).scalar_one()
    assert event.org_id == world.org.id
    assert event.actor_user_id == world.admin.id
    assert event.target_id == world.member.id
    assert event.details == {"from": "member", "to": "admin"}
    listed = await client.get(
        org_url(world, "/audit?action=member.role_changed"), headers=world.h_admin
    )
    assert [e["action"] for e in listed.json()["items"]] == ["member.role_changed"]


async def test_member_cannot_manage_members(client, world):
    r = await client.patch(
        org_url(world, f"/members/{world.admin.id}"),
        json={"status": "suspended"},
        headers=world.h_member,
    )

    assert r.status_code == 403


async def test_admin_cannot_grant_or_remove_or_suspend_owner_403(client, world):
    promote = await client.patch(
        org_url(world, f"/members/{world.member.id}"), json={"role": "owner"}, headers=world.h_admin
    )
    demote = await client.patch(
        org_url(world, f"/members/{world.owner.id}"), json={"role": "member"}, headers=world.h_admin
    )
    suspend = await client.patch(
        org_url(world, f"/members/{world.owner.id}"),
        json={"status": "suspended"},
        headers=world.h_admin,
    )
    remove = await client.delete(
        org_url(world, f"/members/{world.owner.id}"), headers=world.h_admin
    )
    invite = await client.post(
        org_url(world, "/invitations"),
        json={"email": "n@x.com", "role": "owner"},
        headers=world.h_admin,
    )

    assert [r.status_code for r in (promote, demote, suspend, remove, invite)] == [403] * 5


async def test_cannot_remove_last_owner_409(client, world):
    demote = await client.patch(
        org_url(world, f"/members/{world.owner.id}"), json={"role": "admin"}, headers=world.h_owner
    )
    suspend = await client.patch(
        org_url(world, f"/members/{world.owner.id}"),
        json={"status": "suspended"},
        headers=world.h_owner,
    )
    remove = await client.delete(
        org_url(world, f"/members/{world.owner.id}"), headers=world.h_owner
    )

    assert [r.status_code for r in (demote, suspend, remove)] == [409] * 3


async def test_owner_can_promote_and_then_demote_owner(client, world):
    up = await client.patch(
        org_url(world, f"/members/{world.admin.id}"), json={"role": "owner"}, headers=world.h_owner
    )
    down = await client.patch(
        org_url(world, f"/members/{world.owner.id}"), json={"role": "member"}, headers=world.h_owner
    )

    assert up.status_code == 200 and down.status_code == 200


async def test_remove_member_and_self_leave(client, db, world):
    removed = await client.delete(
        org_url(world, f"/members/{world.member.id}"), headers=world.h_admin
    )
    gone = await client.delete(org_url(world, f"/members/{world.member.id}"), headers=world.h_admin)
    other = await client.delete(
        org_url(world, f"/members/{world.admin.id}"), headers=world.h_member
    )

    assert removed.status_code == 204
    assert gone.status_code in (403, 404)
    assert other.status_code == 403
    assert "member.removed" in await audit_actions(db)


async def test_self_leave_without_manage_permission(client, db, settings, world):
    extra = await make_user(db, "extra@x.com")
    await OrgService(db).add_member(world.org, extra, "member")
    await db.commit()
    headers = await login(db, settings, extra, world.org)

    r = await client.delete(org_url(world, f"/members/{extra.id}"), headers=headers)

    assert r.status_code == 204


async def test_member_cannot_invite_403(client, world):
    r = await client.post(
        org_url(world, "/invitations"),
        json={"email": "n@x.com", "role": "member"},
        headers=world.h_member,
    )

    assert r.status_code == 403


async def test_invitation_lifecycle(client, db, world):
    created = await client.post(
        org_url(world, "/invitations"),
        json={"email": "New@X.com", "role": "member"},
        headers=world.h_admin,
    )
    listed = await client.get(org_url(world, "/invitations"), headers=world.h_admin)
    inv = created.json()
    revoked = await client.delete(
        org_url(world, f"/invitations/{inv['id']}"), headers=world.h_admin
    )
    after = await client.get(org_url(world, "/invitations"), headers=world.h_admin)

    assert created.status_code == 201
    assert inv["email"] == "new@x.com"
    assert inv["invite_url"].startswith("http://testserver/invite/")
    assert "invite_url" not in listed.json()["items"][0]
    assert "token_hash" not in listed.json()["items"][0]
    assert revoked.status_code == 204
    assert after.json()["items"] == []
    actions = await audit_actions(db)
    assert "invitation.created" in actions and "invitation.revoked" in actions


async def test_invitation_url_works_for_accept_page(client, world):
    created = await client.post(
        org_url(world, "/invitations"), json={"email": "new@x.com"}, headers=world.h_admin
    )

    page = await client.get(created.json()["invite_url"].replace("http://testserver", ""))

    assert page.status_code == 200


async def test_invite_existing_member_409(client, world):
    r = await client.post(
        org_url(world, "/invitations"),
        json={"email": "Member@x.com", "role": "member"},
        headers=world.h_admin,
    )

    assert r.status_code == 409
    assert r.json() == {"detail": "Already a member"}


async def test_reinvite_revokes_previous(client, world):
    first = await client.post(
        org_url(world, "/invitations"), json={"email": "n@x.com"}, headers=world.h_admin
    )
    second = await client.post(
        org_url(world, "/invitations"), json={"email": "n@x.com"}, headers=world.h_admin
    )

    open_ = (await client.get(org_url(world, "/invitations"), headers=world.h_admin)).json()[
        "items"
    ]
    old = await client.get(first.json()["invite_url"].replace("http://testserver", ""))

    assert [i["id"] for i in open_] == [second.json()["id"]]
    assert first.json()["invite_url"] != second.json()["invite_url"]
    assert old.status_code == 404


async def test_delete_invitation_from_other_org_404(client, db, settings, world):
    other = await OrgService(db).create("Other", world.admin)
    await db.commit()
    h = await login(db, settings, world.admin, other)
    created = await client.post(
        f"{V1}/orgs/{other.id}/invitations", json={"email": "n@x.com"}, headers=h
    )

    r = await client.delete(
        org_url(world, f"/invitations/{created.json()['id']}"), headers=world.h_admin
    )

    assert r.status_code == 404


async def test_api_key_shown_once(client, world):
    created = await client.post(f"{V1}/api-keys", json={"name": "ci"}, headers=world.h_member)
    listed = await client.get(f"{V1}/api-keys", headers=world.h_member)

    assert created.status_code == 201
    key = created.json()["key"]
    assert key.startswith("ohk_")
    assert key not in listed.text
    item = listed.json()["items"][0]
    assert item["name"] == "ci" and item["id"] == created.json()["id"]
    assert "key" not in item and "secret_hash" not in item
    me = await client.get(f"{V1}/me", headers={"Authorization": f"Bearer {key}"})
    assert me.status_code == 200


async def test_api_key_org_requires_membership(client, db, world):
    stranger_org = await OrgService(db).create("Stranger", world.owner)
    await db.commit()

    denied = await client.post(
        f"{V1}/api-keys", json={"name": "k", "org_id": stranger_org.id}, headers=world.h_member
    )
    ok = await client.post(
        f"{V1}/api-keys", json={"name": "k", "org_id": world.org.id}, headers=world.h_member
    )
    admin_ok = await client.post(
        f"{V1}/api-keys", json={"name": "k", "org_id": stranger_org.id}, headers=world.h_root
    )

    assert denied.status_code == 403
    assert ok.status_code == 201
    assert admin_ok.status_code == 201


async def test_api_key_revoke_own_only(client, db, world):
    created = await client.post(f"{V1}/api-keys", json={"name": "k"}, headers=world.h_member)
    kid = created.json()["id"]

    other = await client.delete(f"{V1}/api-keys/{kid}", headers=world.h_admin)
    mine = await client.delete(f"{V1}/api-keys/{kid}", headers=world.h_member)
    key = created.json()["key"]
    dead = await client.get(f"{V1}/me", headers={"Authorization": f"Bearer {key}"})

    assert other.status_code == 404
    assert mine.status_code == 204
    assert dead.status_code == 401
    actions = await audit_actions(db)
    assert "api_key.created" in actions and "api_key.revoked" in actions


async def test_audit_requires_permission_and_paginates(client, world):
    for i in range(3):
        await client.post(
            org_url(world, "/invitations"), json={"email": f"n{i}@x.com"}, headers=world.h_admin
        )

    denied = await client.get(org_url(world, "/audit"), headers=world.h_member)
    page = (await client.get(org_url(world, "/audit?limit=2"), headers=world.h_admin)).json()
    rest = (
        await client.get(
            org_url(world, f"/audit?limit=2&cursor={page['next_cursor']}"), headers=world.h_admin
        )
    ).json()

    assert denied.status_code == 403
    assert len(page["items"]) == 2 and page["next_cursor"]
    assert len(rest["items"]) == 1 and rest["next_cursor"] is None
    ids = [e["id"] for e in page["items"] + rest["items"]]
    assert len(set(ids)) == 3
    assert set(page["items"][0]) >= {
        "id",
        "at",
        "actor_user_id",
        "action",
        "target_type",
        "target_id",
        "details",
    }


async def test_llm_default_never_returns_key(client, db, world):
    empty = await client.get(org_url(world, "/llm-default"), headers=world.h_admin)
    put = await client.put(
        org_url(world, "/llm-default"),
        json={
            "provider": "openai",
            "model": "gpt",
            "base_url": "http://llm",
            "api_key": "sk-secret",
        },
        headers=world.h_admin,
    )
    got = await client.get(org_url(world, "/llm-default"), headers=world.h_admin)

    expected = {"provider": "openai", "model": "gpt", "base_url": "http://llm", "api_key_set": True}
    assert empty.json() == {"provider": None, "model": None, "base_url": None, "api_key_set": False}
    assert put.json() == expected and got.json() == expected
    assert "sk-secret" not in put.text + got.text
    row = (await db.execute(select(OrgLlmSettings))).scalar_one()
    assert row.api_key_enc and "sk-secret" not in row.api_key_enc
    audit = (
        await db.execute(select(AuditEvent).where(AuditEvent.action == "llm_default.updated"))
    ).scalar_one()
    assert "sk-secret" not in str(audit.details)


async def test_llm_default_key_semantics(client, db, world):
    url = org_url(world, "/llm-default")
    await client.put(
        url, json={"provider": "p", "model": "m", "api_key": "sk-1"}, headers=world.h_admin
    )
    kept = await client.put(url, json={"provider": "p", "model": "m2"}, headers=world.h_admin)
    cleared = await client.put(
        url, json={"provider": "p", "model": "m2", "api_key": ""}, headers=world.h_admin
    )

    assert kept.json()["api_key_set"] is True and kept.json()["model"] == "m2"
    assert cleared.json()["api_key_set"] is False


async def test_llm_default_requires_manage(client, world):
    get = await client.get(org_url(world, "/llm-default"), headers=world.h_member)
    put = await client.put(
        org_url(world, "/llm-default"), json={"provider": "p", "model": "m"}, headers=world.h_member
    )

    assert get.status_code == 403 and put.status_code == 403


async def test_llm_default_put_calls_hook(client, public_app, world):
    calls = []

    async def hook(org_id):
        calls.append(org_id)

    public_app.state.gateway.on_llm_default_changed = hook

    await client.put(
        org_url(world, "/llm-default"), json={"provider": "p", "model": "m"}, headers=world.h_admin
    )

    assert calls == [world.org.id]


async def test_admin_org_status_suspend_and_unsuspend(client, db, world):
    url = f"{V1}/admin/orgs/{world.org.id}/status"

    denied = await client.post(url, json={"status": "suspended"}, headers=world.h_owner)
    suspended = await client.post(url, json={"status": "suspended"}, headers=world.h_root)
    inside = await client.get(org_url(world), headers=world.h_root)
    restored = await client.post(url, json={"status": "active"}, headers=world.h_root)
    inside_again = await client.get(org_url(world), headers=world.h_root)
    bad = await client.post(url, json={"status": "weird"}, headers=world.h_root)

    assert denied.status_code == 403
    assert suspended.status_code == 200 and suspended.json()["status"] == "suspended"
    assert inside.status_code == 403  # fail closed inside a suspended org
    assert restored.json()["status"] == "active"
    assert inside_again.status_code == 200
    assert bad.status_code == 422
    assert (await audit_actions(db)).count("org.status_changed") == 2


# Every org-scoped write route: (method, path template, json body)
WRITE_ROUTES = [
    ("PATCH", "/orgs/{org}", {"name": "pwn"}),
    ("DELETE", "/orgs/{org}", None),
    ("PATCH", "/orgs/{org}/members/{victim}", {"role": "admin"}),
    ("DELETE", "/orgs/{org}/members/{victim}", None),
    ("POST", "/orgs/{org}/invitations", {"email": "z@x.com", "role": "member"}),
    ("DELETE", "/orgs/{org}/invitations/{inv}", None),
    ("PUT", "/orgs/{org}/llm-default", {"provider": "p", "model": "m"}),
]


@pytest.mark.parametrize(("method", "template", "body"), WRITE_ROUTES)
async def test_cross_org_permission_is_scoped_to_route_org(
    client, db, settings, method, template, body
):
    alice = await make_user(db, "alice@x.com")
    boss_a = await make_user(db, "bossa@x.com")
    boss_b = await make_user(db, "bossb@x.com")
    victim = await make_user(db, "victim@x.com")
    orgs = OrgService(db)
    org_a = await orgs.create("A", boss_a)
    org_b = await orgs.create("B", boss_b)
    await orgs.add_member(org_a, alice, "admin")
    await orgs.add_member(org_b, alice, "member")
    await orgs.add_member(org_b, victim, "member")
    from edition_gateway.identity.invitations import InvitationService

    inv, _ = await InvitationService(db).create(org_b, "q@x.com", "member", boss_b)
    await db.commit()
    headers = {**await login(db, settings, alice, org_a), "X-Org-Id": org_a.id}
    path = template.format(org=org_b.id, victim=victim.id, inv=inv.id)

    r = await client.request(method, V1 + path, json=body, headers=headers)

    assert r.status_code == 403, r.text
    assert r.json()["detail"].startswith("Missing permission")


async def test_cross_org_read_routes_also_scoped(client, db, settings):
    alice = await make_user(db, "alice@x.com")
    boss = await make_user(db, "boss@x.com")
    orgs = OrgService(db)
    org_a = await orgs.create("A", alice)
    org_b = await orgs.create("B", boss)
    await orgs.add_member(org_b, alice, "member")
    await db.commit()
    headers = {**await login(db, settings, alice, org_a), "X-Org-Id": org_a.id}

    for suffix in ("/audit", "/llm-default", "/invitations"):
        r = await client.get(f"{V1}/orgs/{org_b.id}{suffix}", headers=headers)
        assert r.status_code == 403, suffix
        assert r.json()["detail"].startswith("Missing permission")


async def test_writes_need_csrf_headers(client, world):
    headers = {k: v for k, v in world.h_admin.items() if k != "X-Requested-With"}

    r = await client.patch(org_url(world), json={"name": "x"}, headers=headers)

    assert r.status_code == 403


async def bound_key(db, user, org):
    _, raw = await ApiKeyService(db).create(user, "bound", org_id=org.id)
    await db.commit()
    return {"Authorization": f"Bearer {raw}"}


@pytest.mark.parametrize("bound", [True, False])
async def test_api_key_cannot_manage_api_keys(client, db, world, bound):
    other = await OrgService(db).create("Other", world.member)
    mine, _ = await ApiKeyService(db).create(world.member, "mine")
    _, raw = await ApiKeyService(db).create(
        world.member, "caller", org_id=world.org.id if bound else None
    )
    await db.commit()
    headers = {"Authorization": f"Bearer {raw}"}

    unbound = await client.post(f"{V1}/api-keys", json={"name": "x"}, headers=headers)
    elsewhere = await client.post(
        f"{V1}/api-keys", json={"name": "x", "org_id": other.id}, headers=headers
    )
    revoke = await client.delete(f"{V1}/api-keys/{mine.id}", headers=headers)
    listed = await client.get(f"{V1}/api-keys", headers=headers)

    assert [r.status_code for r in (unbound, elsewhere, revoke, listed)] == [403] * 4
    assert unbound.json() == {"detail": "API keys cannot manage API keys"}


async def test_bound_key_sees_only_its_org(client, db, world):
    other = await OrgService(db).create("Other", world.member)
    await db.commit()
    headers = await bound_key(db, world.member, world.org)

    orgs = (await client.get(f"{V1}/orgs", headers=headers)).json()["items"]
    me = (await client.get(f"{V1}/me", headers=headers)).json()

    assert [o["id"] for o in orgs] == [world.org.id]
    assert [o["id"] for o in me["orgs"]] == [world.org.id]
    assert other.id not in str(me)


async def test_bound_admin_key_cannot_use_instance_routes(client, db, world):
    headers = await bound_key(db, world.root, world.org)
    unbound = {"Authorization": "Bearer " + (await ApiKeyService(db).create(world.root, "u"))[1]}
    await db.commit()

    create = await client.post(f"{V1}/orgs", json={"name": "N"}, headers=headers)
    status = await client.post(
        f"{V1}/admin/orgs/{world.org.id}/status", json={"status": "suspended"}, headers=headers
    )
    allowed = await client.post(f"{V1}/orgs", json={"name": "N"}, headers=unbound)

    assert create.status_code == 403 and status.status_code == 403
    assert allowed.status_code == 201


async def test_admin_status_ignores_org_header(client, world):
    url = f"{V1}/admin/orgs/{world.org.id}/status"
    headers = {**world.h_root, "X-Org-Id": world.org.id}
    suspended = await client.post(url, json={"status": "suspended"}, headers=headers)
    assert suspended.status_code == 200

    restored = await client.post(url, json={"status": "active"}, headers=headers)

    assert restored.status_code == 200 and restored.json()["status"] == "active"


async def test_reinvite_cannot_replace_owner_invitation_without_manage_owners(client, world):
    created = await client.post(
        org_url(world, "/invitations"),
        json={"email": "n@x.com", "role": "owner"},
        headers=world.h_owner,
    )

    r = await client.post(
        org_url(world, "/invitations"),
        json={"email": "n@x.com", "role": "member"},
        headers=world.h_admin,
    )

    assert r.status_code == 403
    listed = (await client.get(org_url(world, "/invitations"), headers=world.h_admin)).json()[
        "items"
    ]
    assert [i["id"] for i in listed] == [created.json()["id"]]


async def test_llm_default_hook_failure_still_returns_result(client, public_app, world, caplog):
    async def hook(org_id):
        raise RuntimeError("boom")

    public_app.state.gateway.on_llm_default_changed = hook

    r = await client.put(
        org_url(world, "/llm-default"), json={"provider": "p", "model": "m"}, headers=world.h_admin
    )

    assert r.status_code == 200
    assert r.json()["model"] == "m"
    assert any(world.org.id in rec.getMessage() and rec.exc_info for rec in caplog.records)
    got = await client.get(org_url(world, "/llm-default"), headers=world.h_admin)
    assert got.json()["model"] == "m"


@pytest.mark.parametrize("case", ["org_suspended", "membership_suspended", "other_org_header"])
async def test_bound_key_list_orgs_keeps_bound_org_checks(client, db, world, case):
    other = await OrgService(db).create("Other", world.member)
    headers = await bound_key(db, world.member, world.org)
    if case == "org_suspended":
        world.org.status = "suspended"
        expected = "Organization is suspended"
    elif case == "membership_suspended":
        (await OrgService(db).membership(world.org.id, world.member.id)).status = "suspended"
        expected = "User membership is suspended"
    else:
        headers["X-Org-Id"] = other.id
        expected = "API key is bound to a different organization"
    await db.commit()

    r = await client.get(f"{V1}/orgs", headers=headers)

    assert r.status_code == 403
    assert r.json() == {"detail": expected}
