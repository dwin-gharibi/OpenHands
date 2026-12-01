"""Workspaces: keys, the Docker driver, the manager, LLM setup, idle stop, and the hooks that stop
or remove workspaces. Nothing here needs Docker; tests/integration runs the real image."""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from edition_gateway.app import GatewayState, create_internal_app, create_public_app
from edition_gateway.db.models import Org, OrgMember, User, Workspace
from edition_gateway.identity import clock
from edition_gateway.identity.orgs import OrgService
from edition_gateway.identity.sessions import SessionService
from edition_gateway.identity.users import UserService
from edition_gateway.security.tokens import hash_token
from edition_gateway.workspaces import idle, keys
from edition_gateway.workspaces import manager as manager_module
from edition_gateway.workspaces.docker_driver import (
    DockerWorkspaceDriver,
    NoFreeSubnetError,
    pick_subnet,
)
from edition_gateway.workspaces.manager import (
    READY_PATHS,
    WorkspaceAccessError,
    WorkspaceManager,
    WorkspaceStartError,
    WorkspaceState,
)
from fakes import FakeDockerClient, FakeDriver

V1 = "/api/edition/v1"
WRITE = {"Origin": "http://testserver", "X-Requested-With": "test"}
ORG_DEFAULT_WRITE = ("POST", "/api/profiles/org-default")


@pytest.fixture
def manager(public_app) -> WorkspaceManager:
    return public_app.state.gateway.workspaces


@pytest.fixture
async def people(db):
    users, orgs = UserService(db), OrgService(db)
    p = SimpleNamespace()
    p.owner = await users.create("owner@x.com")
    p.org = await orgs.create("Acme", p.owner)
    p.bob = await users.create("bob@x.com")
    await orgs.add_member(p.org, p.bob, "member")
    p.other_org = await orgs.create("Other", p.bob)
    await db.commit()
    return p


async def add_member(db, org, email, *, admin=False):
    user = await UserService(db).create(email, is_instance_admin=admin)
    await OrgService(db).add_member(org, user, "member")
    await db.commit()
    return user


async def login(db, settings, user, org=None):
    sessions = SessionService(db, settings.session_ttl_s, settings.session_idle_s)
    _, raw = await sessions.create(user, org.id if org else None, "pytest")
    await db.commit()
    return {"Cookie": f"openhands_auth={raw}", **WRITE}


async def started(manager, user, org) -> Workspace:
    ws = await manager.get_or_create(user, org)
    await manager.ensure_running(ws.id)
    return ws


async def row(db, ws_id) -> Workspace:
    """The workspace as committed now (other sessions write it)."""
    query = select(Workspace).where(Workspace.id == ws_id).execution_options(populate_existing=True)
    return (await db.execute(query)).scalar_one()


def docker_driver(settings, daemon: FakeDockerClient, **overrides) -> DockerWorkspaceDriver:
    if overrides:
        settings = settings.model_copy(update=overrides)
    return DockerWorkspaceDriver(settings, client_factory=lambda: daemon)


# --- keys and records -----------------------------------------------------------------------


async def test_get_or_create_unique(manager, gateway, db, people):
    concurrent = await asyncio.gather(
        *(manager.get_or_create(people.bob, people.org) for _ in range(4))
    )

    again = await manager.get_or_create(people.bob, people.org)
    elsewhere = await manager.get_or_create(people.bob, people.other_org)

    assert {ws.id for ws in concurrent} == {again.id}
    assert elsewhere.id != again.id
    rows = (await db.execute(select(Workspace).where(Workspace.user_id == people.bob.id))).all()
    assert len(rows) == 2
    assert again.status == "stopped"
    llm = keys.llm_key(gateway.crypto, again)
    token = keys.webhook_token(gateway.crypto, again)
    assert hash_token(llm) == again.llm_key_hash and hash_token(token) == again.webhook_token_hash
    stored = (again.session_key_enc, again.llm_key_enc, again.webhook_token_enc)
    for secret in (keys.session_key(gateway.crypto, again), llm, token):
        assert all(secret not in value for value in stored)


async def test_env_has_session_keys_webhook_dnt_no_automation_base_url(
    manager, gateway, people, driver, settings
):
    ws = await started(manager, people.bob, people.org)

    env = driver.envs[-1]

    session = keys.session_key(gateway.crypto, ws)
    assert env["OH_SESSION_API_KEYS_0"] == env["LOCAL_BACKEND_API_KEY"] == session
    assert env["OH_WEBHOOKS_0_BASE_URL"] == (
        f"http://{settings.internal_hostname}:{settings.internal_port}"
        f"/internal/workspaces/{ws.id}/webhooks"
    )
    assert json.loads(env["OH_WEBHOOKS_0_HEADERS"]) == {
        "X-Edition-Webhook-Token": keys.webhook_token(gateway.crypto, ws)
    }
    assert (env["DO_NOT_TRACK"], env["VITE_DO_NOT_TRACK"], env["OH_ENABLE_VSCODE"]) == (
        "1",
        "1",
        "true",
    )
    # Blank, so the image's entrypoint exports no PostHog key to any workspace process.
    assert env["VITE_POSTHOG_API_KEY"] == ""
    assert "AUTOMATION_BASE_URL" not in env


async def test_llm_key_stable_across_restarts_rotated_on_reset(
    manager, db, people, driver, ingress
):
    ws = await started(manager, people.bob, people.org)
    server = ingress.server(driver.host(ws.id))
    first = server.llm_profiles["org-default"]["api_key"]
    assert await manager.stop(await manager.get(ws.id))
    await manager.ensure_running(ws.id)
    after_restart = server.llm_profiles["org-default"]["api_key"]
    sessions = [env["OH_SESSION_API_KEYS_0"] for env in driver.envs]

    await manager.reset(ws.id)

    rotated = server.llm_profiles["org-default"]["api_key"]
    assert first == after_restart != rotated
    assert sessions[0] == sessions[1] != driver.envs[-1]["OH_SESSION_API_KEYS_0"]
    assert await keys.workspace_for_llm_key(db, first) is None
    assert (await keys.workspace_for_llm_key(db, rotated)).id == ws.id
    assert ("remove", ws.id) in driver.calls and ws.id in driver.volumes
    assert (await manager.status(ws.id)) == WorkspaceState("running", None)


# --- ensure_running -------------------------------------------------------------------------


async def test_concurrent_ensure_running_single_container(
    public_app, settings, db, people, ingress
):
    """Two gateways race to start one workspace, and Docker reports a name conflict."""
    daemon = FakeDockerClient()
    gateway = public_app.state.gateway
    managers = []
    for _ in range(2):
        m = WorkspaceManager(
            gateway.db,
            docker_driver(settings, daemon),
            settings,
            gateway.crypto,
            transport=ingress.transport,
        )
        m.poll_interval_s = 0.01
        managers.append(m)
    ws = await managers[0].get_or_create(people.bob, people.org)
    # The other gateway creates the container between this one's lookup and its create.
    daemon.before_create = daemon.create_container_now

    try:
        await asyncio.gather(*(m.ensure_running(ws.id) for m in managers * 3))
    finally:
        for m in managers:
            await m.aclose()

    containers = [c for c in daemon.container_map.values() if c.name == f"oh-ws-{ws.id}"]
    assert len(containers) == 1 and containers[0].status == "running"
    assert daemon.create_attempts == 1
    assert (await row(db, ws.id)).status == "running"


async def test_stuck_starting_recovered(manager, db, people, driver, settings):
    ws = await manager.get_or_create(people.bob, people.org)
    stale = clock.utcnow() - timedelta(seconds=settings.workspace_start_timeout_s + 1)
    await db.execute(
        update(Workspace)
        .where(Workspace.id == ws.id)
        .values(status="starting", status_changed_at=stale)
    )
    await db.commit()
    reported = await manager.status(ws.id)

    await manager.ensure_running(ws.id)

    assert reported.status == "error"
    assert await manager.status(ws.id) == WorkspaceState("running", None)
    assert driver.start_calls == [ws.id]


async def test_running_row_without_container_is_stopped_then_restarted(manager, db, people, driver):
    ws = await started(manager, people.bob, people.org)
    driver.containers[ws.id].status = "stopped"  # e.g. after a host reboot

    reconciled = await manager.reconcile()
    stopped = (await row(db, ws.id)).status
    del driver.containers[ws.id]  # removed out of band while the row says running
    await db.execute(update(Workspace).where(Workspace.id == ws.id).values(status="running"))
    await db.commit()
    await manager.ensure_running(ws.id)

    assert reconciled == [ws.id] and stopped == "stopped"
    assert driver.start_calls == [ws.id, ws.id]
    assert (await row(db, ws.id)).status == "running"


async def test_start_failure_sets_safe_error_and_retry_recovers(manager, gateway, people, driver):
    ws = await manager.get_or_create(people.bob, people.org)
    secret = keys.session_key(gateway.crypto, ws)
    driver.fail_start = RuntimeError(f"daemon echoed {secret}")

    with pytest.raises(WorkspaceStartError) as failed:
        await manager.ensure_running(ws.id)
    state = await manager.status(ws.id)
    driver.fail_start = None
    await manager.ensure_running(ws.id)

    assert state.status == "error" and state.error
    assert secret not in state.error and secret not in str(failed.value)
    assert (await manager.status(ws.id)).status == "running"


async def test_start_waits_for_health_then_times_out(public_app, settings, people, driver, ingress):
    gateway = public_app.state.gateway
    quick = settings.model_copy(update={"workspace_start_timeout_s": 1})
    manager = WorkspaceManager(
        gateway.db, driver, quick, gateway.crypto, transport=ingress.transport
    )
    manager.poll_interval_s = 0.01
    ws = await manager.get_or_create(people.bob, people.org)
    server = ingress.server(driver.host(ws.id))
    server.automation_ok = False

    try:
        with pytest.raises(WorkspaceStartError) as failed:
            await manager.ensure_running(ws.id)
        timed_out = await manager.status(ws.id)
        server.automation_ok = True
        await manager.ensure_running(ws.id)
    finally:
        await manager.aclose()

    health = [r for r in ingress.for_host(driver.host(ws.id)) if r.path == READY_PATHS[1]]
    assert str(failed.value) == timed_out.error == manager_module.START_TIMED_OUT
    assert timed_out.status == "error" and len(health) > 2  # polled until the deadline
    assert (await manager.status(ws.id)).status == "running"


async def test_touch_writes_at_most_once_per_minute(manager, db, people, monkeypatch):
    ws = await manager.get_or_create(people.bob, people.org)
    now = [1000.0]
    monkeypatch.setattr(manager_module, "monotonic", lambda: now[0])

    await manager.touch(ws.id)
    first = (await row(db, ws.id)).last_active_at
    await db.execute(update(Workspace).where(Workspace.id == ws.id).values(last_active_at=None))
    await db.commit()
    await manager.touch(ws.id)
    within_minute = (await row(db, ws.id)).last_active_at
    now[0] += 61
    await manager.touch(ws.id)

    assert first is not None and within_minute is None
    assert (await row(db, ws.id)).last_active_at is not None


# --- LLM setup ------------------------------------------------------------------------------


async def test_llm_setup_profile_body_shape_and_agent_profile_ref(
    manager, gateway, people, driver, ingress, settings
):
    """A fresh workspace: the seeded ``default`` agent profile is active with a dangling ref."""
    ws = await manager.get_or_create(people.bob, people.org)
    host = driver.host(ws.id)
    server = ingress.server(host)
    seeded = server.add_agent_profile("default", llm_profile_ref="default", secret_refs=None)
    server.active_agent_profile_id = seeded["id"]

    await manager.ensure_running(ws.id)

    posts = [(r.path, r.body) for r in ingress.for_host(host) if r.method == "POST"]
    assert posts == [
        (
            "/api/profiles/org-default",
            {
                "llm": {
                    "model": "litellm_proxy/default",
                    "base_url": f"http://{settings.internal_hostname}:{settings.internal_port}/llm",
                    "api_key": keys.llm_key(gateway.crypto, ws),
                },
                "include_secrets": True,
            },
        ),
        ("/api/profiles/org-default/activate", None),
        (
            "/api/agent-profiles/default",
            {"agent_kind": "openhands", "llm_profile_ref": "org-default", "secret_refs": None},
        ),
        (f"/api/agent-profiles/{seeded['id']}/activate", {}),
    ]
    # Tri-state refs: null means all of the person's saved items, [] would mean none.
    agent_body = posts[2][1]
    assert agent_body["secret_refs"] is None
    assert all(agent_body.get(field) is None for field in ("integration_refs", "mcp_server_refs"))
    session = keys.session_key(gateway.crypto, ws)
    assert {r.headers.get("X-Session-API-Key") for r in ingress.for_host(host)} == {session}
    assert server.active_profile == "org-default"
    assert server.agent_profiles["default"]["llm_profile_ref"] == "org-default"
    assert server.active_agent_profile_id == seeded["id"]


async def test_llm_setup_respects_personal_choice(manager, people, driver, ingress):
    ws = await manager.get_or_create(people.bob, people.org)
    server = ingress.server(driver.host(ws.id))
    server.llm_profiles["mine"] = {"model": "openai/gpt-x"}
    server.active_profile = "mine"
    server.active_agent_profile_id = server.add_agent_profile("default", llm_profile_ref="mine")[
        "id"
    ]

    await manager.ensure_running(ws.id)

    assert ingress.writes(driver.host(ws.id)) == [ORG_DEFAULT_WRITE]
    assert server.active_profile == "mine"
    assert server.agent_profiles["default"]["llm_profile_ref"] == "mine"


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        # A restart: org-default is active and is re-activated so settings get the stored key.
        ("org_default_active", [ORG_DEFAULT_WRITE, ("POST", "/api/profiles/org-default/activate")]),
        # The active profile was deleted: org-default takes over.
        ("stale_active", [ORG_DEFAULT_WRITE, ("POST", "/api/profiles/org-default/activate")]),
        # The person's own agent profile is active: fix default's dangling ref, never switch.
        ("own_agent_active", [ORG_DEFAULT_WRITE, ("POST", "/api/agent-profiles/default")]),
        # An ACP ``default`` uses no LLM profile; it is the person's choice and stays as is.
        ("acp_default", [ORG_DEFAULT_WRITE, ("POST", "/api/profiles/org-default/activate")]),
    ],
)
async def test_llm_setup_activation_rules(case, expected, manager, people, driver, ingress):
    ws = await manager.get_or_create(people.bob, people.org)
    server = ingress.server(driver.host(ws.id))
    if case == "org_default_active":
        server.llm_profiles["org-default"] = {"model": "litellm_proxy/default"}
        server.active_profile = "org-default"
        server.add_agent_profile("default", llm_profile_ref="org-default")
    elif case == "stale_active":
        server.active_profile = "deleted-profile"
        server.add_agent_profile("default", llm_profile_ref="org-default")
    elif case == "acp_default":
        server.add_agent_profile("default", agent_kind="acp", acp_server="claude-code")
    else:
        server.llm_profiles["mine"] = {"model": "openai/gpt-x"}
        server.active_profile = "mine"
        server.add_agent_profile("default", llm_profile_ref="default")
    own = server.add_agent_profile("research", llm_profile_ref="mine")
    if case == "own_agent_active":
        server.active_agent_profile_id = own["id"]
    else:
        server.active_agent_profile_id = server.agent_profiles["default"]["id"]

    await manager.ensure_running(ws.id)

    assert ingress.writes(driver.host(ws.id)) == expected
    if case == "own_agent_active":
        assert server.active_agent_profile_id == own["id"]
        assert server.agent_profiles["default"]["llm_profile_ref"] == "org-default"
        assert server.active_profile == "mine"
    if case == "acp_default":
        assert server.agent_profiles["default"]["agent_kind"] == "acp"


async def test_reapply_on_llm_default_change(
    client, manager, db, settings, people, driver, ingress, caplog
):
    carol = await add_member(db, people.org, "carol@x.com")
    dave = await add_member(db, people.org, "dave@x.com")
    applied = await started(manager, people.bob, people.org)
    failing = await started(manager, carol, people.org)
    stopped = await manager.get_or_create(dave, people.org)
    elsewhere = await started(manager, people.bob, people.other_org)
    ingress.server(driver.host(failing.id)).fail[ORG_DEFAULT_WRITE] = 500
    before = {ws.id: len(ingress.writes(driver.host(ws.id))) for ws in (applied, elsewhere)}
    headers = await login(db, settings, people.owner, people.org)

    r = await client.put(
        f"{V1}/orgs/{people.org.id}/llm-default",
        json={"provider": "openai", "model": "gpt-x"},
        headers=headers,
    )

    assert r.status_code == 200
    assert ingress.writes(driver.host(applied.id))[before[applied.id]] == ORG_DEFAULT_WRITE
    assert len(ingress.writes(driver.host(elsewhere.id))) == before[elsewhere.id]
    assert ingress.for_host(driver.host(stopped.id)) == []
    assert any(failing.id in rec.getMessage() and rec.exc_info for rec in caplog.records)


async def test_reapply_concurrency_is_bounded(manager, db, people, ingress):
    users = [await add_member(db, people.org, f"u{i}@x.com") for i in range(4)]
    workspaces = [await started(manager, user, people.org) for user in users]
    manager.reapply_concurrency = 2
    ingress.delay = 0.02
    ingress.max_in_flight = 0

    await manager.reapply_llm_for_org(people.org.id)

    assert ingress.max_in_flight == 2
    for ws in workspaces:
        assert ingress.writes(f"oh-ws-{ws.id}:8000").count(ORG_DEFAULT_WRITE) == 2


# --- idle stop and maintenance --------------------------------------------------------------


async def test_idle_stop_respects_running_conversations_and_schedules(
    manager, db, settings, people, driver, ingress
):
    users = [await add_member(db, people.org, f"idle{i}@x.com") for i in range(8)]
    ws = [await started(manager, user, people.org) for user in users]
    old = clock.utcnow() - timedelta(minutes=settings.workspace_idle_minutes + 1)
    idle_ids = [w.id for i, w in enumerate(ws) if i != 6]  # ws[6] was active recently
    await db.execute(update(Workspace).where(Workspace.id.in_(idle_ids)).values(last_active_at=old))
    await db.commit()
    servers = [ingress.server(driver.host(w.id)) for w in ws]
    cron = {"trigger": {"type": "cron", "schedule": "0 9 * * *"}}
    servers[1].conversations["running"] = 1
    servers[2].conversations["waiting_for_confirmation"] = 1
    servers[3].automations = [{**cron, "enabled": True, "state": "ACTIVE"}]
    servers[4].automations = [
        {**cron, "enabled": False, "state": "INACTIVE"},
        {"trigger": {"type": "event", "source": "github"}, "enabled": True, "state": "ACTIVE"},
    ]
    servers[5].fail[("GET", "/api/conversations/count")] = 502  # cannot tell: keep it
    servers[7].automations_total = 150  # more than one page: one of the rest may be scheduled

    stopped = await idle.stop_idle(manager)

    assert sorted(stopped) == sorted([ws[0].id, ws[4].id])
    for i, w in enumerate(ws):
        expected = "stopped" if i in (0, 4) else "running"
        assert (await row(db, w.id)).status == expected, i
        assert driver.containers[w.id].status == expected


async def test_orphan_sweep_removes_unknown_containers_keeps_volumes(
    manager, people, driver, caplog
):
    ws = await started(manager, people.bob, people.org)
    driver.seed("stray")

    swept = await manager.sweep_orphans()

    assert swept == ["stray"]
    assert "stray" not in driver.containers and "stray" not in driver.networks
    assert "stray" in driver.volumes
    assert driver.containers[ws.id].status == "running"
    assert any("oh-ws-stray-home" in rec.getMessage() for rec in caplog.records)


async def test_revoked_access_stops_workspaces_keeps_rows_and_volumes(manager, db, people, driver):
    keep = await add_member(db, people.org, "keep@x.com")
    suspended_member = await add_member(db, people.org, "susp@x.com")
    removed = await add_member(db, people.org, "gone@x.com")
    suspended_user = await add_member(db, people.org, "user@x.com")
    root = await UserService(db).create("root@x.com", is_instance_admin=True)
    await db.commit()
    revoked = [
        await started(manager, user, people.org)
        for user in (suspended_member, removed, suspended_user)
    ]
    revoked.append(await started(manager, people.bob, people.other_org))
    kept = [await started(manager, user, people.org) for user in (keep, root)]
    await db.execute(
        update(OrgMember).where(OrgMember.user_id == suspended_member.id).values(status="suspended")
    )
    await db.delete(await db.get(OrgMember, (people.org.id, removed.id)))
    await db.execute(update(User).where(User.id == suspended_user.id).values(status="suspended"))
    await db.execute(update(Org).where(Org.id == people.other_org.id).values(status="suspended"))
    await db.commit()

    stopped = await manager.stop_revoked()

    assert sorted(stopped) == sorted(ws.id for ws in revoked)
    for ws in revoked:
        assert (await row(db, ws.id)).status == "stopped"
        assert driver.containers[ws.id].status == "stopped" and ws.id in driver.volumes
    for ws in kept:
        assert (await row(db, ws.id)).status == "running"
    assert not [call for call in driver.calls if call[0] in ("remove", "purge")]
    with pytest.raises(WorkspaceAccessError):
        await manager.ensure_running(revoked[0].id)


@pytest.mark.parametrize("action", ["remove_member", "suspend_member", "suspend_org"])
async def test_access_change_routes_stop_workspaces(
    action, client, manager, db, settings, people, driver
):
    ws = await started(manager, people.bob, people.org)
    owner = await login(db, settings, people.owner, people.org)
    member_url = f"{V1}/orgs/{people.org.id}/members/{people.bob.id}"

    if action == "remove_member":
        r = await client.delete(member_url, headers=owner)
    elif action == "suspend_member":
        r = await client.patch(member_url, json={"status": "suspended"}, headers=owner)
    else:
        root = await UserService(db).create("root@x.com", is_instance_admin=True)
        await db.commit()
        r = await client.post(
            f"{V1}/admin/orgs/{people.org.id}/status",
            json={"status": "suspended"},
            headers=await login(db, settings, root),
        )

    assert r.status_code in (200, 204)
    assert driver.containers[ws.id].status == "stopped"
    assert (await row(db, ws.id)).status == "stopped"


async def test_access_hook_failure_is_logged(client, public_app, db, settings, people, caplog):
    async def boom(org_id):
        raise RuntimeError("docker down")

    public_app.state.gateway.on_access_changed = boom
    owner = await login(db, settings, people.owner, people.org)

    r = await client.patch(
        f"{V1}/orgs/{people.org.id}/members/{people.bob.id}",
        json={"status": "suspended"},
        headers=owner,
    )

    assert r.status_code == 200
    member = await db.get(OrgMember, (people.org.id, people.bob.id))
    await db.refresh(member)
    assert member.status == "suspended"
    assert any(people.org.id in rec.getMessage() and rec.exc_info for rec in caplog.records)


async def test_delete_org_removes_its_workspaces_and_volumes(
    client, manager, db, settings, people, driver
):
    ws = await started(manager, people.bob, people.org)
    elsewhere = await started(manager, people.bob, people.other_org)

    r = await client.delete(
        f"{V1}/orgs/{people.org.id}", headers=await login(db, settings, people.owner, people.org)
    )

    assert r.status_code == 204
    assert ("purge", ws.id) in driver.calls
    assert ws.id not in set(driver.containers) | driver.networks | driver.volumes
    assert driver.containers[elsewhere.id].status == "running"


async def test_delete_org_hook_failure_still_204(client, public_app, db, settings, people, caplog):
    async def boom(workspace_ids):
        raise RuntimeError("docker down")

    public_app.state.gateway.on_org_deleted = boom
    org_id = people.org.id

    r = await client.delete(
        f"{V1}/orgs/{org_id}", headers=await login(db, settings, people.owner, people.org)
    )

    assert r.status_code == 204
    assert (await db.execute(select(Org.id).where(Org.id == org_id))).first() is None
    assert any(org_id in rec.getMessage() and rec.exc_info for rec in caplog.records)


async def test_idle_loop_runs_once_per_process_and_survives_errors(settings, monkeypatch, caplog):
    ticks = []

    async def flaky_tick(manager):
        ticks.append(manager)
        if len(ticks) == 1:
            raise RuntimeError("tick failed")

    monkeypatch.setattr(idle, "tick", flaky_tick)
    state = GatewayState(settings, driver=FakeDriver(), idle_interval_s=0.01)
    public, internal = create_public_app(settings, state), create_internal_app(settings, state)

    def loops():
        return [t for t in asyncio.all_tasks() if t.get_name() == idle.TASK_NAME]

    async with public.router.lifespan_context(public):
        async with internal.router.lifespan_context(internal):
            running = loops()
            for _ in range(200):
                if len(ticks) >= 3:
                    break
                await asyncio.sleep(0.01)
        still_running = loops()
    after = loops()

    assert len(running) == 1 and still_running == running and after == []
    assert len(ticks) >= 3
    assert any("tick failed" in str(rec.exc_info[1]) for rec in caplog.records if rec.exc_info)


# --- Docker driver (fake daemon) ------------------------------------------------------------


def test_subnet_allocation_skips_used():
    pool = "10.231.0.0/16"

    assert pick_subnet(pool, 28, ["172.17.0.0/16"]) == "10.231.0.0/28"
    assert pick_subnet(pool, 28, ["10.231.0.0/28", "10.231.0.16/28"]) == "10.231.0.32/28"
    assert pick_subnet(pool, 28, ["10.231.0.0/24", "fd00::/64"]) == "10.231.1.0/28"
    with pytest.raises(NoFreeSubnetError):
        pick_subnet("10.231.0.0/27", 28, ["10.231.0.0/28", "10.231.0.16/28"])


async def test_network_create_retries_next_subnet_on_overlap(settings):
    daemon = FakeDockerClient()
    daemon.overlap_subnets.add("10.231.0.0/28")  # a concurrent create took it after the listing
    driver = docker_driver(settings, daemon)

    await driver.start(Workspace(id="w1", user_id="u1", org_id="o1"), {})

    assert daemon.network_map["oh-ws-w1"].subnet == "10.231.0.16/28"


async def test_host_mode_publishes_ephemeral_loopback_ports(settings):
    daemon = FakeDockerClient()
    driver = docker_driver(settings, daemon)
    a = Workspace(id="a1", user_id="u1", org_id="o1")
    b = Workspace(id="b2", user_id="u2", org_id="o1")

    await driver.start(a, {"K": "a"})
    await driver.start(b, {"K": "b"})

    created = daemon.container_map["oh-ws-a1"]
    assert created.kwargs["ports"] == {
        "8000/tcp": ("127.0.0.1", None),
        "8001/tcp": ("127.0.0.1", None),
    }
    assert created.kwargs["extra_hosts"] == {settings.internal_hostname: "host-gateway"}
    assert created.kwargs["environment"] == {"K": "a"}
    assert created.kwargs["volumes"] == {
        "oh-ws-a1-home": {"bind": "/home/openhands/.openhands", "mode": "rw"},
        "oh-ws-a1-projects": {"bind": "/projects", "mode": "rw"},
    }
    assert {k: v for k, v in created.labels.items() if k != "edition.spec"} == {
        "edition.managed": "true",
        "edition.workspace_id": "a1",
        "edition.user_id": "u1",
        "edition.org_id": "o1",
    }
    urls = [await driver.ingress_url(a), await driver.editor_url(a), await driver.ingress_url(b)]
    assert all(url.startswith("http://127.0.0.1:") for url in urls)
    assert len(set(urls)) == 3
    assert await driver.status(a) == "running"


async def test_docker_mode_joins_gateway_to_workspace_network(settings):
    daemon = FakeDockerClient()
    driver = docker_driver(settings, daemon, gateway_container="edition-gw")
    ws = Workspace(id="w1", user_id="u1", org_id="o1")

    await driver.start(ws, {})
    await driver.stop(ws)
    await driver.start(ws, {})  # already connected: fine
    endpoints = dict(daemon.network_map["oh-ws-w1"].endpoints)
    created = daemon.container_map["oh-ws-w1"]
    urls = (await driver.ingress_url(ws), await driver.editor_url(ws))
    await driver.remove(ws, keep_volumes=False)

    assert endpoints == {"edition-gw": [settings.internal_hostname]}
    assert "ports" not in created.kwargs and "extra_hosts" not in created.kwargs
    assert urls == ("http://oh-ws-w1:8000", "http://oh-ws-w1:8001")
    assert "oh-ws-w1" not in daemon.network_map and daemon.volume_map == {}
    assert await driver.status(ws) == "missing"


async def test_driver_reuses_container_until_its_configuration_changes(settings):
    daemon = FakeDockerClient()
    driver = docker_driver(settings, daemon)
    ws = Workspace(id="w1", user_id="u1", org_id="o1")

    first = await driver.start(ws, {"K": "1"})
    await driver.stop(ws)
    stopped = await driver.status(ws)
    again = await driver.start(ws, {"K": "1"})
    changed = await driver.start(ws, {"K": "2"})
    kept = await driver.remove(ws)

    assert stopped == "stopped"
    assert first == again != changed
    assert kept == ["oh-ws-w1-home", "oh-ws-w1-projects"]
    assert set(daemon.volume_map) == set(kept) and daemon.container_map == {}


async def test_docker_client_created_lazily(settings):
    made = []

    def factory():
        made.append(1)
        return FakeDockerClient()

    state = GatewayState(settings, driver=DockerWorkspaceDriver(settings, client_factory=factory))
    untouched = list(made)
    await state.workspaces.driver.managed_workspace_ids()
    await state.workspaces.driver.managed_workspace_ids()

    assert untouched == [] and made == [1]


async def test_cleanup_all_and_orphan_listing_use_the_managed_label(settings):
    daemon = FakeDockerClient()
    driver = docker_driver(settings, daemon, gateway_container="edition-gw")
    await driver.start(Workspace(id="w1", user_id="u1", org_id="o1"), {})
    daemon.volumes.create("unrelated", labels={})

    listed = await driver.managed_workspace_ids()
    await driver.cleanup_all()

    assert listed == {"w1"}
    assert daemon.container_map == {}
    assert set(daemon.network_map) == {"bridge"}
    assert set(daemon.volume_map) == {"unrelated"}
