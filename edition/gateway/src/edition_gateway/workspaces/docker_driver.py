"""Docker implementation of the workspace driver.

Per workspace: container ``oh-ws-<id>`` running the pinned image unmodified, its own bridge
network ``oh-ws-<id>`` on a /28 from ``docker_subnet_pool``, and two named volumes,
``oh-ws-<id>-home`` (``/home/openhands/.openhands``) and ``oh-ws-<id>-projects`` (``/projects``).
Everything carries ``edition.managed=true``, ``edition.instance=<instance_id>`` and the workspace,
user and org ids. Listing, the orphan sweep and ``cleanup_all`` only see this installation's
resources, so several installations (or test runs) can share a daemon.

Docker mode (``gateway_container`` set): the gateway container joins each workspace network
under the alias ``internal_hostname``, and URLs use the container name. Host mode (tests, dev):
the workspace reaches the host through ``host-gateway`` and publishes 8000 and 8001 on
127.0.0.1 with ephemeral ports, which the URLs read back from the container.

The Docker SDK is synchronous; every call runs in a worker thread. The client is created on
first use, so building the driver never needs a daemon.
"""

import asyncio
import hashlib
import ipaddress
import json
import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from typing import Any

import docker
from docker.errors import APIError, NotFound
from docker.types import IPAMConfig, IPAMPool

from ..db.models import Workspace
from ..settings import EditionSettings
from .driver import ContainerStatus, WorkspaceDriverError, WorkspaceNotRunningError

log = logging.getLogger("edition.workspaces")

MANAGED_LABEL = "edition.managed"
INSTANCE_LABEL = "edition.instance"
WORKSPACE_LABEL = "edition.workspace_id"
USER_LABEL = "edition.user_id"
ORG_LABEL = "edition.org_id"
# Hash of the image and environment the container was created with; a mismatch recreates it.
SPEC_LABEL = "edition.spec"

INGRESS_PORT = 8000
EDITOR_PORT = 8001
HOME_MOUNT = "/home/openhands/.openhands"
PROJECTS_MOUNT = "/projects"
LOOPBACK = "127.0.0.1"
STOP_TIMEOUT_S = 10
SUBNET_ATTEMPTS = 8


class NoFreeSubnetError(WorkspaceDriverError):
    """The subnet pool has no /N left that overlaps nothing in use."""


def container_name(workspace_id: str) -> str:
    return f"oh-ws-{workspace_id}"


def network_name(workspace_id: str) -> str:
    return f"oh-ws-{workspace_id}"


def volume_names(workspace_id: str) -> tuple[str, str]:
    return f"oh-ws-{workspace_id}-home", f"oh-ws-{workspace_id}-projects"


def pick_subnet(pool: str, prefix_len: int, used: Iterable[str]) -> str:
    """The first /``prefix_len`` of ``pool`` that overlaps none of the ``used`` networks."""
    candidates = ipaddress.ip_network(pool)
    taken = []
    for value in used:
        try:
            network = ipaddress.ip_network(value, strict=False)
        except ValueError:
            continue
        if network.version == candidates.version:
            taken.append(network)
    for candidate in candidates.subnets(new_prefix=prefix_len):
        if not any(candidate.overlaps(network) for network in taken):
            return str(candidate)
    raise NoFreeSubnetError(f"No free /{prefix_len} subnet left in {pool}")


def _explanation(exc: APIError) -> str:
    return str(exc.explanation or "").lower()


class DockerWorkspaceDriver:
    def __init__(
        self, settings: EditionSettings, *, client_factory: Callable[[], Any] = docker.from_env
    ) -> None:
        self._settings = settings
        self._client_factory = client_factory
        self._client: Any = None
        self._client_lock = threading.Lock()

    @property
    def host_mode(self) -> bool:
        return not self._settings.gateway_container

    @property
    def label_filter(self) -> dict[str, list[str]]:
        """Docker ``filters`` matching this installation's resources only."""
        return {
            "label": [
                f"{MANAGED_LABEL}=true",
                f"{INSTANCE_LABEL}={self._settings.instance_id}",
            ]
        }

    def _docker(self) -> Any:
        with self._client_lock:
            if self._client is None:
                self._client = self._client_factory()
            return self._client

    # --- WorkspaceDriver ----------------------------------------------------------------

    async def start(self, ws: Workspace, env: Mapping[str, str]) -> str:
        return await asyncio.to_thread(self._start, ws.id, ws.user_id, ws.org_id, dict(env))

    async def stop(self, ws: Workspace) -> None:
        await asyncio.to_thread(self._stop, ws.id)

    async def status(self, ws: Workspace) -> ContainerStatus:
        return await asyncio.to_thread(self._status, ws.id)

    async def ingress_url(self, ws: Workspace) -> str:
        return await self._url(ws.id, INGRESS_PORT)

    async def editor_url(self, ws: Workspace) -> str:
        return await self._url(ws.id, EDITOR_PORT)

    async def remove(self, ws: Workspace, keep_volumes: bool = True) -> list[str]:
        return await self.remove_by_id(ws.id, keep_volumes=keep_volumes)

    async def remove_by_id(self, workspace_id: str, keep_volumes: bool = True) -> list[str]:
        return await asyncio.to_thread(self._remove, workspace_id, keep_volumes)

    async def attach(self, ws: Workspace) -> None:
        if not self.host_mode:
            await asyncio.to_thread(self._attach, ws.id)

    async def managed_workspace_ids(self) -> set[str]:
        return await asyncio.to_thread(self._managed_ids)

    async def running_workspace_ids(self) -> set[str]:
        return await asyncio.to_thread(self._running_ids)

    async def cleanup_all(self) -> None:
        await asyncio.to_thread(self._cleanup_all)

    # --- sync implementation (worker threads) -------------------------------------------

    def _start(self, ws_id: str, user_id: str, org_id: str, env: dict[str, str]) -> str:
        client = self._docker()
        labels = {
            MANAGED_LABEL: "true",
            INSTANCE_LABEL: self._settings.instance_id,
            WORKSPACE_LABEL: ws_id,
            USER_LABEL: user_id,
            ORG_LABEL: org_id,
        }
        network = self._ensure_network(client, ws_id, labels)
        for name in volume_names(ws_id):
            client.volumes.create(name=name, labels=labels)  # returns an existing volume as is
        spec = self._spec(env)
        container = self._container(client, ws_id)
        if container is not None and container.labels.get(SPEC_LABEL) != spec:
            # New keys (a reset), image or settings: recreate on the same volumes.
            log.info("Recreating the container of workspace %s: its configuration changed", ws_id)
            container.remove(force=True)
            container = None
        if container is None:
            container = self._create_container(client, ws_id, labels, spec, env, network)
        if not self.host_mode:
            self._connect_gateway(network)
        container.start()  # a no-op when it is already running
        return container.id

    def _create_container(
        self,
        client: Any,
        ws_id: str,
        labels: dict[str, str],
        spec: str,
        env: dict[str, str],
        network: Any,
    ) -> Any:
        home, projects = volume_names(ws_id)
        kwargs: dict[str, Any] = {
            "image": self._settings.workspace_image,
            "name": container_name(ws_id),
            "labels": {**labels, SPEC_LABEL: spec},
            "environment": env,
            "volumes": {
                home: {"bind": HOME_MOUNT, "mode": "rw"},
                projects: {"bind": PROJECTS_MOUNT, "mode": "rw"},
            },
            "network": network.name,
            "detach": True,
        }
        if self.host_mode:
            kwargs["ports"] = {
                f"{INGRESS_PORT}/tcp": (LOOPBACK, None),
                f"{EDITOR_PORT}/tcp": (LOOPBACK, None),
            }
            kwargs["extra_hosts"] = {self._settings.internal_hostname: "host-gateway"}
        try:
            return client.containers.create(**kwargs)
        except APIError as exc:
            if exc.status_code != 409:
                raise
        # The name was taken between our lookup and our create. A concurrent start made the
        # same container: use it. Anything else (older keys, image or settings): replace it.
        existing = client.containers.get(container_name(ws_id))
        if existing.labels.get(SPEC_LABEL) == spec:
            return existing
        log.info("Replacing a conflicting container of workspace %s", ws_id)
        existing.remove(force=True)
        return client.containers.create(**kwargs)

    def _ensure_network(self, client: Any, ws_id: str, labels: dict[str, str]) -> Any:
        name = network_name(ws_id)
        try:
            return client.networks.get(name)
        except NotFound:
            pass
        rejected: set[str] = set()
        for _ in range(SUBNET_ATTEMPTS):
            subnet = pick_subnet(
                self._settings.docker_subnet_pool,
                self._settings.docker_subnet_prefix_len,
                self._used_subnets(client) | rejected,
            )
            try:
                return client.networks.create(
                    name,
                    driver="bridge",
                    ipam=IPAMConfig(pool_configs=[IPAMPool(subnet=subnet)]),
                    labels=labels,
                )
            except APIError as exc:
                if exc.status_code == 409:  # a concurrent start created this network
                    return client.networks.get(name)
                if "overlap" not in _explanation(exc):
                    raise
                # A concurrent create took this subnet after we listed: try the next one.
                rejected.add(subnet)
        raise WorkspaceDriverError(f"Could not allocate a subnet for workspace {ws_id}")

    @staticmethod
    def _used_subnets(client: Any) -> set[str]:
        used = set()
        for network in client.networks.list():
            for config in (network.attrs.get("IPAM") or {}).get("Config") or []:
                if config.get("Subnet"):
                    used.add(config["Subnet"])
        return used

    def _attach(self, ws_id: str) -> None:
        self._connect_gateway(self._docker().networks.get(network_name(ws_id)))

    def _connect_gateway(self, network: Any) -> None:
        try:
            network.connect(
                self._settings.gateway_container, aliases=[self._settings.internal_hostname]
            )
        except APIError as exc:
            if "already exists" not in _explanation(exc):
                raise

    def _spec(self, env: dict[str, str]) -> str:
        blob = json.dumps(
            {
                "image": self._settings.workspace_image,
                "env": env,
                # The mode, not the gateway's container name: a recreated gateway container
                # must not recreate every workspace.
                "host_mode": self.host_mode,
                "internal_hostname": self._settings.internal_hostname,
            },
            sort_keys=True,
        )
        return hashlib.sha256(blob.encode()).hexdigest()

    @staticmethod
    def _container(client: Any, ws_id: str) -> Any | None:
        try:
            return client.containers.get(container_name(ws_id))
        except NotFound:
            return None

    def _stop(self, ws_id: str) -> None:
        container = self._container(self._docker(), ws_id)
        if container is not None:
            container.stop(timeout=STOP_TIMEOUT_S)

    def _status(self, ws_id: str) -> ContainerStatus:
        container = self._container(self._docker(), ws_id)
        if container is None:
            return "missing"
        return "running" if container.status == "running" else "stopped"

    async def _url(self, ws_id: str, port: int) -> str:
        if not self.host_mode:
            return f"http://{container_name(ws_id)}:{port}"
        return await asyncio.to_thread(self._published_url, ws_id, port)

    def _published_url(self, ws_id: str, port: int) -> str:
        container = self._container(self._docker(), ws_id)
        if container is None:
            raise WorkspaceNotRunningError(f"Workspace {ws_id} has no container")
        ports = (container.attrs.get("NetworkSettings") or {}).get("Ports") or {}
        for binding in ports.get(f"{port}/tcp") or []:
            if binding.get("HostPort"):
                return f"http://{LOOPBACK}:{binding['HostPort']}"
        raise WorkspaceNotRunningError(f"Workspace {ws_id} has no published port {port}")

    def _remove(self, ws_id: str, keep_volumes: bool) -> list[str]:
        client = self._docker()
        container = self._container(client, ws_id)
        if container is not None:
            container.remove(force=True)
        self._remove_network(client, network_name(ws_id))
        kept = []
        for name in volume_names(ws_id):
            try:
                volume = client.volumes.get(name)
            except NotFound:
                continue
            if keep_volumes:
                kept.append(name)
            else:
                volume.remove(force=True)
        return kept

    @staticmethod
    def _remove_network(client: Any, name: str) -> None:
        try:
            network = client.networks.get(name)
        except NotFound:
            return
        # Docker refuses to remove a network with endpoints, e.g. the gateway container.
        for endpoint in list(network.attrs.get("Containers") or {}):
            try:
                network.disconnect(endpoint, force=True)
            except APIError:
                pass  # already gone
        try:
            network.remove()
        except NotFound:
            pass

    def _managed_ids(self) -> set[str]:
        client = self._docker()
        ours = self.label_filter
        ids = {
            c.labels.get(WORKSPACE_LABEL) for c in client.containers.list(all=True, filters=ours)
        }
        for network in client.networks.list(filters=ours):
            ids.add((network.attrs.get("Labels") or {}).get(WORKSPACE_LABEL))
        ids.discard(None)
        return ids

    def _running_ids(self) -> set[str]:
        running = self._docker().containers.list(filters=self.label_filter)  # running ones only
        return {c.labels.get(WORKSPACE_LABEL) for c in running} - {None}

    def _cleanup_all(self) -> None:
        client = self._docker()
        ours = self.label_filter
        for container in client.containers.list(all=True, filters=ours):
            try:
                container.remove(force=True)
            except NotFound:
                pass
        for network in client.networks.list(filters=ours):
            self._remove_network(client, network.name)
        for volume in client.volumes.list(filters=ours):
            try:
                volume.remove(force=True)
            except NotFound:
                pass
