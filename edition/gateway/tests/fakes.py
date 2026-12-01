"""Test doubles for workspaces: a driver, a recording ingress and a Docker client, none of which
need a Docker daemon."""

import asyncio
import ipaddress
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
import requests
from docker.errors import APIError, NotFound

# --- FakeDriver ------------------------------------------------------------------------------


@dataclass
class FakeContainer:
    ref: str
    env: dict[str, str]
    status: str = "running"


class FakeDriver:
    """A WorkspaceDriver keeping containers, networks and volumes in memory.

    Ingress and editor URLs look like Docker mode (``http://oh-ws-<id>:8000``); pair it with
    ``FakeIngress``, which answers any host.
    """

    def __init__(self) -> None:
        self.containers: dict[str, FakeContainer] = {}
        self.networks: set[str] = set()
        self.volumes: set[str] = set()
        self.created = 0
        self.start_calls: list[str] = []
        self.envs: list[dict[str, str]] = []
        self.calls: list[tuple[str, str]] = []
        self.fail_start: BaseException | None = None
        self.fail_status: BaseException | None = None
        self.start_hook: Callable[[], Awaitable[None]] | None = None  # awaited inside start()
        self.stop_delay = 0.0
        self.stops_in_flight = 0
        self.max_stops_in_flight = 0

    @staticmethod
    def volume_names(workspace_id: str) -> list[str]:
        return [f"oh-ws-{workspace_id}-home", f"oh-ws-{workspace_id}-projects"]

    def host(self, workspace_id: str) -> str:
        return f"oh-ws-{workspace_id}:8000"

    def seed(self, workspace_id: str, *, status: str = "running") -> None:
        """Managed resources that exist whatever the database says."""
        self.containers[workspace_id] = FakeContainer(f"ctr-{workspace_id}", {}, status)
        self.networks.add(workspace_id)
        self.volumes.add(workspace_id)

    async def start(self, ws, env: Mapping[str, str]) -> str:
        self.start_calls.append(ws.id)
        self.calls.append(("start", ws.id))
        if self.start_hook is not None:
            await self.start_hook()
        if self.fail_start is not None:
            raise self.fail_start
        self.networks.add(ws.id)
        self.volumes.add(ws.id)
        container = self.containers.get(ws.id)
        if container is None or container.env != dict(env):
            self.created += 1
            container = FakeContainer(f"ctr-{ws.id}-{self.created}", dict(env))
            self.containers[ws.id] = container
        container.status = "running"
        self.envs.append(dict(env))
        return container.ref

    async def stop(self, ws) -> None:
        self.calls.append(("stop", ws.id))
        self.stops_in_flight += 1
        self.max_stops_in_flight = max(self.max_stops_in_flight, self.stops_in_flight)
        try:
            if self.stop_delay:
                await asyncio.sleep(self.stop_delay)
            if ws.id in self.containers:
                self.containers[ws.id].status = "stopped"
        finally:
            self.stops_in_flight -= 1

    async def status(self, ws) -> str:
        if self.fail_status is not None:
            raise self.fail_status
        container = self.containers.get(ws.id)
        return "missing" if container is None else container.status

    async def attach(self, ws) -> None:
        self.calls.append(("attach", ws.id))

    async def running_workspace_ids(self) -> set[str]:
        return {ws_id for ws_id, c in self.containers.items() if c.status == "running"}

    async def ingress_url(self, ws) -> str:
        return f"http://oh-ws-{ws.id}:8000"

    async def editor_url(self, ws) -> str:
        return f"http://oh-ws-{ws.id}:8001"

    async def remove(self, ws, keep_volumes: bool = True) -> list[str]:
        return await self.remove_by_id(ws.id, keep_volumes=keep_volumes)

    async def remove_by_id(self, workspace_id: str, keep_volumes: bool = True) -> list[str]:
        self.calls.append(("remove" if keep_volumes else "purge", workspace_id))
        self.containers.pop(workspace_id, None)
        self.networks.discard(workspace_id)
        if not keep_volumes:
            self.volumes.discard(workspace_id)
        return self.volume_names(workspace_id) if workspace_id in self.volumes else []

    async def managed_workspace_ids(self) -> set[str]:
        return set(self.containers) | self.networks

    async def cleanup_all(self) -> None:
        self.containers.clear()
        self.networks.clear()
        self.volumes.clear()


# --- FakeIngress -----------------------------------------------------------------------------


@dataclass
class Recorded:
    method: str
    host: str
    path: str
    params: dict[str, str]
    headers: httpx.Headers
    body: Any


@dataclass
class FakeAgentServer:
    """One workspace's Agent Server and automation service, as far as the gateway uses them."""

    alive: bool = True
    automation_ok: bool = True
    llm_profiles: dict[str, dict] = field(default_factory=dict)
    active_profile: str | None = None
    agent_profiles: dict[str, dict] = field(default_factory=dict)
    active_agent_profile_id: str | None = None
    conversations: dict[str, int] = field(default_factory=dict)
    automations: list[dict] = field(default_factory=list)
    automations_total: int | None = None
    fail: dict[tuple[str, str], int] = field(default_factory=dict)

    def add_agent_profile(self, name: str, **profile: Any) -> dict:
        stored = {"agent_kind": "openhands", **profile, "id": str(uuid.uuid4()), "name": name}
        self.agent_profiles[name] = stored
        return stored


class FakeIngress:
    """httpx transport standing in for every workspace ingress; records each request.

    State is kept per ``host:port``, so each workspace has its own Agent Server. The profile
    endpoints follow ``profiles_router.py`` and ``agent_profiles_router.py``: listing agent
    profiles seeds and activates ``default`` when no profile is active, referencing the active LLM
    profile or, without one, the dangling name ``default``. ``hook``, when set, is awaited with
    each recorded request before it is answered: tests use it to act mid-request.
    """

    def __init__(self) -> None:
        self.servers: dict[str, FakeAgentServer] = {}
        self.requests: list[Recorded] = []
        self.delay = 0.0
        self.in_flight = 0
        self.max_in_flight = 0
        self.hook: Callable[[Recorded], Awaitable[None]] | None = None
        self.transport = httpx.MockTransport(self._handle)

    def server(self, host: str) -> FakeAgentServer:
        return self.servers.setdefault(host, FakeAgentServer())

    def for_host(self, host: str) -> list[Recorded]:
        return [r for r in self.requests if r.host == host]

    def writes(self, host: str) -> list[tuple[str, str]]:
        return [(r.method, r.path) for r in self.for_host(host) if r.method != "GET"]

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        host = request.url.netloc.decode()
        body = json.loads(request.content) if request.content else None
        recorded = Recorded(
            request.method, host, request.url.path, dict(request.url.params), request.headers, body
        )
        self.requests.append(recorded)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.hook is not None:
                await self.hook(recorded)
            if self.delay:
                await asyncio.sleep(self.delay)
            return self._route(self.server(host), request.method, request.url.path, body, request)
        finally:
            self.in_flight -= 1

    def _route(
        self, s: FakeAgentServer, method: str, path: str, body: Any, request: httpx.Request
    ) -> httpx.Response:
        if (method, path) in s.fail:
            return httpx.Response(s.fail[(method, path)], json={"detail": "injected"})
        parts = path.strip("/").split("/")
        if path == "/alive":
            return httpx.Response(200 if s.alive else 503, json={"status": "ok"})
        if path == "/api/automation/health":
            return httpx.Response(200 if s.automation_ok else 503, json={"status": "ok"})
        if path == "/api/profiles" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "profiles": [{"name": name} for name in s.llm_profiles],
                    "active_profile": s.active_profile,
                },
            )
        if parts[:2] == ["api", "profiles"] and len(parts) == 3 and method == "POST":
            s.llm_profiles[parts[2]] = body["llm"]
            return httpx.Response(201, json={"name": parts[2]})
        if parts[:2] == ["api", "profiles"] and parts[3:] == ["activate"] and method == "POST":
            if parts[2] not in s.llm_profiles:
                return httpx.Response(404, json={"detail": "not found"})
            s.active_profile = parts[2]
            return httpx.Response(200, json={"name": parts[2]})
        if path == "/api/agent-profiles" and method == "GET":
            ids = {p["id"] for p in s.agent_profiles.values()}
            if s.active_agent_profile_id not in ids:
                default = s.agent_profiles.get("default") or s.add_agent_profile(
                    "default", llm_profile_ref=s.active_profile or "default", secret_refs=None
                )
                s.active_agent_profile_id = default["id"]
            return httpx.Response(
                200,
                json={
                    "profiles": [
                        {
                            "id": p["id"],
                            "name": p["name"],
                            "agent_kind": p.get("agent_kind"),
                            "llm_profile_ref": p.get("llm_profile_ref"),
                        }
                        for p in s.agent_profiles.values()
                    ],
                    "active_agent_profile_id": s.active_agent_profile_id,
                },
            )
        if parts[:2] == ["api", "agent-profiles"] and parts[3:] == ["activate"]:
            if parts[2] not in {p["id"] for p in s.agent_profiles.values()}:
                return httpx.Response(404, json={"detail": "not found"})
            s.active_agent_profile_id = parts[2]
            return httpx.Response(200, json={"id": parts[2]})
        if parts[:2] == ["api", "agent-profiles"] and len(parts) == 3:
            name = parts[2]
            if method == "GET":
                if name not in s.agent_profiles:
                    return httpx.Response(404, json={"detail": "not found"})
                return httpx.Response(200, json={"name": name, "profile": s.agent_profiles[name]})
            existing = s.agent_profiles.get(name)
            profile_id = existing["id"] if existing else str(uuid.uuid4())
            s.agent_profiles[name] = {**body, "id": profile_id, "name": name}
            return httpx.Response(201, json={"name": name})
        if path == "/api/conversations/count":
            return httpx.Response(200, json=s.conversations.get(request.url.params["status"], 0))
        if path == "/api/automation/v1":
            total = len(s.automations) if s.automations_total is None else s.automations_total
            return httpx.Response(200, json={"automations": s.automations, "total": total})
        return httpx.Response(404, json={"detail": f"no route {method} {path}"})


# --- FakeDockerClient ------------------------------------------------------------------------


def api_error(status: int, explanation: str, cls: type[APIError] = APIError) -> APIError:
    response = requests.Response()
    response.status_code = status
    return cls(f"{status} error", response=response, explanation=explanation)


def _label_filter(filters: Mapping[str, Any] | None) -> list[tuple[str, str | None]]:
    """Docker's label filter: ``key`` or ``key=value``, one or a list, all of which must match."""
    if not filters or "label" not in filters:
        return []
    values = filters["label"]
    pairs = []
    for value in [values] if isinstance(values, str) else values:
        key, sep, wanted = value.partition("=")
        pairs.append((key, wanted if sep else None))
    return pairs


def _matches(labels: Mapping[str, str], wanted: list[tuple[str, str | None]]) -> bool:
    return all(
        key in labels if value is None else labels.get(key) == value for key, value in wanted
    )


class FakeDockerContainer:
    def __init__(self, daemon: "FakeDockerClient", name: str, kwargs: dict) -> None:
        self._daemon = daemon
        self.id = uuid.uuid4().hex
        self.name = name
        self.kwargs = kwargs
        self.labels = dict(kwargs.get("labels") or {})
        self.status = "created"
        self._ports: dict[str, list[dict[str, str]]] = {}

    @property
    def attrs(self) -> dict:
        return {
            "Id": self.id,
            "Name": f"/{self.name}",
            "Config": {"Labels": self.labels},
            "NetworkSettings": {"Ports": dict(self._ports)},
        }

    def start(self) -> None:
        if self.status == "running":
            return
        self.status = "running"
        for port, binding in (self.kwargs.get("ports") or {}).items():
            self._daemon.next_port += 1
            self._ports[port] = [{"HostIp": binding[0], "HostPort": str(self._daemon.next_port)}]

    def stop(self, timeout: int | None = None) -> None:
        self.status = "exited"
        self._ports = {}

    def remove(self, force: bool = False) -> None:
        if self.status == "running" and not force:
            raise api_error(409, "cannot remove a running container")
        self._daemon.container_map.pop(self.name, None)


class FakeDockerNetwork:
    def __init__(self, daemon: "FakeDockerClient", name: str, subnet: str | None, labels) -> None:
        self._daemon = daemon
        self.id = uuid.uuid4().hex
        self.name = name
        self.subnet = subnet
        self.labels = dict(labels or {})
        self.endpoints: dict[str, list[str]] = {}

    @property
    def attrs(self) -> dict:
        return {
            "Name": self.name,
            "Id": self.id,
            "Labels": self.labels,
            "IPAM": {"Config": [{"Subnet": self.subnet}] if self.subnet else []},
            "Containers": {key: {"Name": key} for key in self.endpoints},
        }

    def connect(self, container, aliases: list[str] | None = None) -> None:
        key = container if isinstance(container, str) else container.name
        if key in self.endpoints:
            raise api_error(403, f"endpoint with name {key} already exists in network {self.name}")
        self.endpoints[key] = list(aliases or [])

    def disconnect(self, container, force: bool = False) -> None:
        key = container if isinstance(container, str) else container.name
        if key not in self.endpoints:
            raise api_error(500, f"container {key} is not connected to network {self.name}")
        del self.endpoints[key]

    def remove(self) -> None:
        attached = [
            c.name
            for c in self._daemon.container_map.values()
            if c.kwargs.get("network") == self.name
        ]
        if self.endpoints or attached:
            raise api_error(403, f"error while removing network: {self.name} has active endpoints")
        self._daemon.network_map.pop(self.name, None)


class FakeDockerVolume:
    def __init__(self, daemon: "FakeDockerClient", name: str, labels) -> None:
        self._daemon = daemon
        self.name = name
        self.attrs = {"Name": name, "Labels": dict(labels or {})}

    def remove(self, force: bool = False) -> None:
        for container in self._daemon.container_map.values():
            if self.name in (container.kwargs.get("volumes") or {}):
                raise api_error(409, f"volume is in use - [{container.id}]")
        self._daemon.volume_map.pop(self.name, None)


class _Containers:
    def __init__(self, daemon: "FakeDockerClient") -> None:
        self._d = daemon

    def get(self, name_or_id: str) -> FakeDockerContainer:
        for container in self._d.container_map.values():
            if name_or_id in (container.name, container.id):
                return container
        raise api_error(404, f"No such container: {name_or_id}", NotFound)

    def create(self, image: str, name: str, **kwargs: Any) -> FakeDockerContainer:
        self._d.create_attempts += 1
        if self._d.before_create is not None:
            hook, self._d.before_create = self._d.before_create, None
            hook(name, {"image": image, **kwargs})
        if name in self._d.container_map:
            raise api_error(409, f'Conflict. The container name "/{name}" is already in use')
        container = FakeDockerContainer(self._d, name, {"image": image, **kwargs})
        self._d.container_map[name] = container
        return container

    def list(self, all: bool = False, filters: Mapping[str, Any] | None = None) -> list:
        wanted = _label_filter(filters)
        return [
            c
            for c in self._d.container_map.values()
            if (all or c.status == "running") and _matches(c.labels, wanted)
        ]


class _Networks:
    def __init__(self, daemon: "FakeDockerClient") -> None:
        self._d = daemon

    def get(self, name: str) -> FakeDockerNetwork:
        if name not in self._d.network_map:
            raise api_error(404, f"network {name} not found", NotFound)
        return self._d.network_map[name]

    def create(self, name: str, driver: str | None = None, ipam=None, labels=None, **kw):
        if name in self._d.network_map:
            raise api_error(409, f"network with name {name} already exists")
        subnet = ipam["Config"][0]["Subnet"] if ipam and ipam.get("Config") else None
        if subnet is not None:
            wanted = ipaddress.ip_network(subnet)
            taken = [n.subnet for n in self._d.network_map.values() if n.subnet]
            if subnet in self._d.overlap_subnets or any(
                wanted.overlaps(ipaddress.ip_network(t)) for t in taken
            ):
                self._d.overlap_subnets.discard(subnet)
                raise api_error(
                    403, "invalid pool request: Pool overlaps with other one on this address space"
                )
        network = FakeDockerNetwork(self._d, name, subnet, labels)
        self._d.network_map[name] = network
        return network

    def list(self, filters: Mapping[str, Any] | None = None) -> list:
        wanted = _label_filter(filters)
        return [n for n in self._d.network_map.values() if _matches(n.labels, wanted)]


class _Volumes:
    def __init__(self, daemon: "FakeDockerClient") -> None:
        self._d = daemon

    def create(self, name: str, labels=None, **kw) -> FakeDockerVolume:
        if name not in self._d.volume_map:
            self._d.volume_map[name] = FakeDockerVolume(self._d, name, labels)
        return self._d.volume_map[name]

    def get(self, name: str) -> FakeDockerVolume:
        if name not in self._d.volume_map:
            raise api_error(404, f"get {name}: no such volume", NotFound)
        return self._d.volume_map[name]

    def list(self, filters: Mapping[str, Any] | None = None) -> list:
        wanted = _label_filter(filters)
        return [v for v in self._d.volume_map.values() if _matches(v.attrs["Labels"], wanted)]


class FakeDockerClient:
    """The slice of ``docker.DockerClient`` the Docker driver uses, kept in memory.

    ``before_create(name, kwargs)`` runs once inside the next container create, before the name
    check: a test uses it to create the container "from another gateway" and so force a name
    conflict. ``overlap_subnets`` holds subnets whose next network create fails with Docker's
    overlap error although no listed network uses them (a concurrent create took them).
    """

    def __init__(self) -> None:
        self.container_map: dict[str, FakeDockerContainer] = {}
        self.network_map: dict[str, FakeDockerNetwork] = {}
        self.volume_map: dict[str, FakeDockerVolume] = {}
        self.next_port = 32767
        self.create_attempts = 0
        self.before_create: Callable[[str, dict], None] | None = None
        self.overlap_subnets: set[str] = set()
        self.containers = _Containers(self)
        self.networks = _Networks(self)
        self.volumes = _Volumes(self)
        self.network_map["bridge"] = FakeDockerNetwork(self, "bridge", "172.17.0.0/16", {})

    def create_container_now(self, name: str, kwargs: dict) -> None:
        """What a concurrent create from another gateway leaves behind."""
        self.container_map[name] = FakeDockerContainer(self, name, kwargs)
