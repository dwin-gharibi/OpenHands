"""What the workspace manager needs from a container runtime."""

from collections.abc import Mapping
from typing import Literal, Protocol

from ..db.models import Workspace

ContainerStatus = Literal["running", "stopped", "missing"]


class WorkspaceDriverError(RuntimeError):
    """A runtime failure. Its message never contains a secret."""


class WorkspaceNotRunningError(WorkspaceDriverError):
    """The workspace has no running container to reach."""


class WorkspaceDriver(Protocol):
    async def start(self, ws: Workspace, env: Mapping[str, str]) -> str:
        """Create (or reuse) the workspace's container, network and volumes and start it.
        Returns the container reference."""
        ...

    async def stop(self, ws: Workspace) -> None:
        """Stop the container; keep it, its network and its volumes."""
        ...

    async def status(self, ws: Workspace) -> ContainerStatus: ...

    async def ingress_url(self, ws: Workspace) -> str:
        """Base URL of the workspace ingress (Agent Server and automation, port 8000)."""
        ...

    async def editor_url(self, ws: Workspace) -> str:
        """Base URL of the workspace editor (VS Code, port 8001)."""
        ...

    async def remove(self, ws: Workspace, keep_volumes: bool = True) -> list[str]:
        """Remove the container and network, and the volumes unless ``keep_volumes``.
        Returns the names of the workspace volumes that still exist."""
        ...

    async def remove_by_id(self, workspace_id: str, keep_volumes: bool = True) -> list[str]:
        """``remove`` for a workspace that may have no row any more."""
        ...

    async def attach(self, ws: Workspace) -> None:
        """Make sure the gateway can reach the workspace (idempotent). In Docker mode this
        re-joins the gateway container to the workspace network, e.g. after the gateway
        container was recreated; otherwise it does nothing."""
        ...

    async def managed_workspace_ids(self) -> set[str]:
        """Workspace ids named by this installation's containers and networks (not volumes)."""
        ...

    async def running_workspace_ids(self) -> set[str]:
        """Workspace ids of this installation's running containers."""
        ...

    async def cleanup_all(self) -> None:
        """Remove every container, network and volume of this installation. For tests and e2e."""
        ...
