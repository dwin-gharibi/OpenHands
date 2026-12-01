"""The official workspace image, unmodified, on a real Docker daemon (host mode).

Excluded from the default run; run with ``uv run pytest -q -m docker tests/integration``.
Everything a test creates carries this run's random installation id and is removed by
``cleanup_all`` in the fixture finalizer, also on failure; other installations are left alone.
"""

import asyncio
import uuid

import docker
import httpx
import pytest

from edition_gateway.app import GatewayState
from edition_gateway.identity.orgs import OrgService
from edition_gateway.identity.users import UserService
from edition_gateway.workspaces import keys
from edition_gateway.workspaces.docker_driver import container_name

pytestmark = pytest.mark.docker

MOUNTS = ("/home/openhands/.openhands", "/projects")
# Every process's environment, one variable per line: any non-empty PostHog key, plus
# DO_NOT_TRACK=1 as proof that the environments were actually read. Run it as the image's own
# user: it owns every workspace process, and root in a container cannot read other users'
# /proc/<pid>/environ (no CAP_SYS_PTRACE).
TELEMETRY_SCAN = (
    "for f in /proc/[0-9]*/environ; do { tr '\\0' '\\n' < \"$f\"; } 2>/dev/null; done"
    " | grep -E 'POSTHOG[A-Za-z0-9_]*KEY=.|^DO_NOT_TRACK=1$' | sort -u; true"
)


@pytest.fixture
async def real(settings):
    # Host mode even when the tests themselves run inside a container (CI).
    state = GatewayState(
        settings.model_copy(update={"gateway_container": None}), idle_interval_s=3600
    )
    await state.start()
    try:
        yield state
    finally:
        try:
            await state.stop()
        finally:
            await state.workspaces.driver.cleanup_all()


@pytest.fixture
def daemon():
    client = docker.from_env()
    yield client
    client.close()


async def person(state: GatewayState, email: str):
    async with state.db() as db:
        user = await UserService(db).create(email)
        org = await OrgService(db).create(f"Org of {email}", user)
    return user, org


def http(base_url: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=base_url, trust_env=False, timeout=60)


async def create_conversation(ingress: str, key: dict[str, str]) -> str:
    async with http(ingress) as client:
        created = await client.post(
            "/api/conversations",
            headers=key,
            json={
                "workspace": {"kind": "LocalWorkspace", "working_dir": "/projects"},
                "agent_settings": {
                    "agent_kind": "openhands",
                    "llm": {
                        "model": "litellm_proxy/default",
                        "base_url": "http://gateway:8081/llm",
                        "api_key": "unused",
                    },
                },
            },
        )
    assert created.status_code == 201, created.status_code
    return created.json()["id"]


def runtime_user(state: GatewayState, daemon) -> str:
    return daemon.images.get(state.settings.workspace_image).attrs["Config"]["User"]


def write_to_mounts(container, user: str) -> None:
    """As the image's own runtime user, which must be able to write to both named volumes."""
    for mount in MOUNTS:
        result = container.exec_run(["sh", "-c", f"echo kept > {mount}/kept.txt"], user=user)
        assert result.exit_code == 0, result.output


def read_from_mounts(container, user: str) -> list[tuple[int, bytes]]:
    results = [container.exec_run(["cat", f"{mount}/kept.txt"], user=user) for mount in MOUNTS]
    return [(result.exit_code, result.output.strip()) for result in results]


async def test_real_workspace_starts_alive_and_requires_key(real, daemon):
    user, org = await person(real, "alice@x.com")
    ws = await real.workspaces.get_or_create(user, org)

    await real.workspaces.ensure_running(ws.id)

    ingress = await real.workspaces.driver.ingress_url(ws)
    key = {"X-Session-API-Key": keys.session_key(real.crypto, ws)}
    async with http(ingress) as client:
        alive = await client.get("/alive")
        anonymous = await client.get("/api/settings")
        keyed = await client.get("/api/settings", headers=key)
        profiles = (await client.get("/api/profiles", headers=key)).json()
        agent = (await client.get("/api/agent-profiles/default", headers=key)).json()
    container = daemon.containers.get(container_name(ws.id))
    scan = container.exec_run(["sh", "-c", TELEMETRY_SCAN])  # as the image's user
    # A dangling ``default`` with a field of the person's own: the next LLM setup (here a
    # re-apply) repairs the reference only, and the real Agent Server accepts the merged payload.
    dangling = {k: v for k, v in agent["profile"].items() if k not in ("id", "name", "revision")}
    dangling.update(llm_profile_ref="gone", persona="A careful reviewer.")
    async with http(ingress) as client:
        saved = await client.post("/api/agent-profiles/default", headers=key, json=dangling)
        await real.workspaces.reapply_llm_for_org(org.id)
        repaired = (await client.get("/api/agent-profiles/default", headers=key)).json()
    assert ingress.startswith("http://127.0.0.1:")
    assert alive.status_code == 200
    assert anonymous.status_code == 401 and keyed.status_code == 200
    assert profiles["active_profile"] == "org-default"
    assert agent["profile"]["llm_profile_ref"] == "org-default"
    # No workspace process holds a PostHog key (Agent Server, automation, ingress, editor).
    assert scan.output.decode().split() == ["DO_NOT_TRACK=1"]
    assert saved.status_code == 201
    assert repaired["profile"]["llm_profile_ref"] == "org-default"
    assert repaired["profile"]["persona"] == "A careful reviewer."


async def test_missing_container_recreated_from_volumes(real, daemon):
    """Chats and project files survive the container being removed out of band."""
    user, org = await person(real, "bob@x.com")
    ws = await real.workspaces.get_or_create(user, org)
    await real.workspaces.ensure_running(ws.id)
    key = {"X-Session-API-Key": keys.session_key(real.crypto, ws)}
    conversation_id = await create_conversation(await real.workspaces.driver.ingress_url(ws), key)
    original = daemon.containers.get(container_name(ws.id))
    write_to_mounts(original, runtime_user(real, daemon))
    original.remove(force=True)

    await real.workspaces.ensure_running(ws.id)

    recreated = daemon.containers.get(container_name(ws.id))
    assert recreated.id != original.id
    async with http(await real.workspaces.driver.ingress_url(ws)) as client:
        conversation = await client.get(f"/api/conversations/{conversation_id}", headers=key)
    assert conversation.status_code == 200
    assert conversation.json()["id"] == conversation_id
    assert read_from_mounts(recreated, runtime_user(real, daemon)) == [(0, b"kept"), (0, b"kept")]


async def test_reset_rotates_keys_and_keeps_data(real, daemon):
    user, org = await person(real, "erin@x.com")
    ws = await real.workspaces.get_or_create(user, org)
    await real.workspaces.ensure_running(ws.id)
    old_key = {"X-Session-API-Key": keys.session_key(real.crypto, ws)}
    conversation_id = await create_conversation(
        await real.workspaces.driver.ingress_url(ws), old_key
    )
    write_to_mounts(daemon.containers.get(container_name(ws.id)), runtime_user(real, daemon))

    await real.workspaces.reset(ws.id)

    fresh = await real.workspaces.get(ws.id)
    new_key = {"X-Session-API-Key": keys.session_key(real.crypto, fresh)}
    async with http(await real.workspaces.driver.ingress_url(fresh)) as client:
        with_old = await client.get("/api/settings", headers=old_key)
        with_new = await client.get("/api/settings", headers=new_key)
        conversation = await client.get(f"/api/conversations/{conversation_id}", headers=new_key)
    container = daemon.containers.get(container_name(ws.id))
    assert fresh.status == "running" and new_key != old_key
    assert (with_old.status_code, with_new.status_code) == (401, 200)
    assert conversation.status_code == 200
    assert read_from_mounts(container, runtime_user(real, daemon)) == [(0, b"kept"), (0, b"kept")]


async def test_cleanup_all_removes_labelled_resources(real, daemon):
    """Two workspaces start side by side on their own loopback ports, then cleanup removes all."""
    (u1, o1), (u2, o2) = await person(real, "carol@x.com"), await person(real, "dave@x.com")
    w1 = await real.workspaces.get_or_create(u1, o1)
    w2 = await real.workspaces.get_or_create(u2, o2)
    await asyncio.gather(
        real.workspaces.ensure_running(w1.id), real.workspaces.ensure_running(w2.id)
    )
    urls = {await real.workspaces.driver.ingress_url(w) for w in (w1, w2)}
    for url in urls:
        async with http(url) as client:
            assert (await client.get("/alive")).status_code == 200
    ours = real.workspaces.driver.label_filter
    labelled = (
        daemon.containers.list(all=True, filters=ours),
        daemon.networks.list(filters=ours),
        daemon.volumes.list(filters=ours),
    )

    await real.workspaces.driver.cleanup_all()

    assert len(urls) == 2 and all(url.startswith("http://127.0.0.1:") for url in urls)
    assert [len(found) for found in labelled] == [2, 2, 4]
    assert daemon.containers.list(all=True, filters=ours) == []
    assert daemon.networks.list(filters=ours) == []
    assert daemon.volumes.list(filters=ours) == []


async def test_cleanup_all_spares_other_installations(real, daemon):
    other = {
        "edition.managed": "true",
        "edition.instance": f"other-{uuid.uuid4().hex[:8]}",
        "edition.workspace_id": "elsewhere",
    }
    name = f"oh-ws-other-{uuid.uuid4().hex[:8]}"
    network = daemon.networks.create(name, driver="bridge", labels=other)
    volume = daemon.volumes.create(name, labels=other)
    container = daemon.containers.create(
        real.settings.workspace_image, name=name, entrypoint=["true"], labels=other
    )
    try:
        listed = await real.workspaces.driver.managed_workspace_ids()
        swept = await real.workspaces.sweep_orphans()
        await real.workspaces.driver.cleanup_all()
        survivors = (
            daemon.networks.get(network.id).name,
            daemon.volumes.get(volume.name).name,
            daemon.containers.get(container.id).name,
        )
    finally:
        for remove in (
            lambda: container.remove(force=True, v=True),  # v: the image's anonymous volumes too
            network.remove,
            lambda: volume.remove(force=True),
        ):
            try:
                remove()
            except docker.errors.NotFound:
                pass

    assert "elsewhere" not in listed and swept == []
    assert survivors == (name, name, name)
