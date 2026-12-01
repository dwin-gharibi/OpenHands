"""The official workspace image, unmodified, on a real Docker daemon (host mode).

Excluded from the default run; run with ``uv run pytest -q -m docker tests/integration``.
Everything a test creates is removed by ``cleanup_all`` in the fixture finalizer, also on failure.
"""

import asyncio

import docker
import httpx
import pytest

from edition_gateway.app import GatewayState
from edition_gateway.identity.orgs import OrgService
from edition_gateway.identity.users import UserService
from edition_gateway.workspaces import keys
from edition_gateway.workspaces.docker_driver import MANAGED_FILTER, container_name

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
    state = GatewayState(settings, idle_interval_s=3600)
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
    assert ingress.startswith("http://127.0.0.1:")
    assert alive.status_code == 200
    assert anonymous.status_code == 401 and keyed.status_code == 200
    assert profiles["active_profile"] == "org-default"
    assert agent["profile"]["llm_profile_ref"] == "org-default"
    # No workspace process holds a PostHog key (Agent Server, automation, ingress, editor).
    assert scan.output.decode().split() == ["DO_NOT_TRACK=1"]


async def test_missing_container_recreated_from_volumes(real, daemon):
    """Chats and project files survive the container being removed out of band."""
    user, org = await person(real, "bob@x.com")
    ws = await real.workspaces.get_or_create(user, org)
    await real.workspaces.ensure_running(ws.id)
    key = {"X-Session-API-Key": keys.session_key(real.crypto, ws)}
    async with http(await real.workspaces.driver.ingress_url(ws)) as client:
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
    conversation_id = created.json()["id"]
    # The image's own runtime user must be able to write to both named volumes.
    runtime_user = daemon.images.get(real.settings.workspace_image).attrs["Config"]["User"]
    original = daemon.containers.get(container_name(ws.id))
    for mount in MOUNTS:
        result = original.exec_run(["sh", "-c", f"echo kept > {mount}/kept.txt"], user=runtime_user)
        assert result.exit_code == 0, result.output
    original.remove(force=True)

    await real.workspaces.ensure_running(ws.id)

    recreated = daemon.containers.get(container_name(ws.id))
    assert recreated.id != original.id
    async with http(await real.workspaces.driver.ingress_url(ws)) as client:
        conversation = await client.get(f"/api/conversations/{conversation_id}", headers=key)
    assert conversation.status_code == 200
    assert conversation.json()["id"] == conversation_id
    for mount in MOUNTS:
        result = recreated.exec_run(["cat", f"{mount}/kept.txt"], user=runtime_user)
        assert (result.exit_code, result.output.strip()) == (0, b"kept")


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
    labelled = (
        daemon.containers.list(all=True, filters=MANAGED_FILTER),
        daemon.networks.list(filters=MANAGED_FILTER),
        daemon.volumes.list(filters=MANAGED_FILTER),
    )

    await real.workspaces.driver.cleanup_all()

    assert len(urls) == 2 and all(url.startswith("http://127.0.0.1:") for url in urls)
    assert [len(found) for found in labelled] == [2, 2, 4]
    assert daemon.containers.list(all=True, filters=MANAGED_FILTER) == []
    assert daemon.networks.list(filters=MANAGED_FILTER) == []
    assert daemon.volumes.list(filters=MANAGED_FILTER) == []
