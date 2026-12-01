"""Workspace maintenance, every minute: stop workspaces whose person lost access, sweep orphaned
containers, mark running rows whose container died as stopped, and stop idle workspaces.

A workspace counts as idle only when all of these hold; when a check cannot be made, it keeps
running:

- ``last_active_at`` is older than ``workspace_idle_minutes``;
- no conversation is ``running`` or ``waiting_for_confirmation``;
- no enabled automation has a schedule trigger (any trigger type but ``event``, as Canvas reads
  them), so scheduled automations keep their workspace alive.
"""

import asyncio
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from ..db.models import Workspace
from ..identity import clock
from ..identity.clock import as_utc

if TYPE_CHECKING:
    from .manager import WorkspaceManager

log = logging.getLogger("edition.workspaces")

TASK_NAME = "edition-workspace-maintenance"
TICK_INTERVAL_S = 60.0
AUTOMATIONS_PAGE = 100


async def stop_idle(manager: "WorkspaceManager") -> list[str]:
    """Stop every running workspace that is idle; return their ids."""
    cutoff = clock.utcnow() - timedelta(minutes=manager.settings.workspace_idle_minutes)
    stopped = []
    for ws in await manager.running_workspaces():
        last = as_utc(ws.last_active_at or ws.status_changed_at or ws.created_at)
        if last is not None and last > cutoff:
            continue
        try:
            busy = await _busy(manager, ws)
        except Exception:
            log.warning(
                "Could not tell whether workspace %s is idle; leaving it running",
                ws.id,
                exc_info=True,
            )
            continue
        if not busy and await manager.stop(ws):
            log.info("Stopped idle workspace %s", ws.id)
            stopped.append(ws.id)
    return stopped


async def _busy(manager: "WorkspaceManager", ws: Workspace) -> bool:
    http = manager.http
    ingress = (await manager.driver.ingress_url(ws)).rstrip("/")
    headers = manager.workspace_headers(ws)
    for status in ("running", "waiting_for_confirmation"):
        response = await http.get(
            f"{ingress}/api/conversations/count", params={"status": status}, headers=headers
        )
        response.raise_for_status()
        if int(response.json()) > 0:
            return True
    response = await http.get(
        f"{ingress}/api/automation/v1", params={"limit": AUTOMATIONS_PAGE}, headers=headers
    )
    response.raise_for_status()
    page = response.json()
    automations = page.get("automations") or []
    if (page.get("total") or 0) > len(automations):
        return True  # more than one page: assume one of the rest is scheduled
    return any(_scheduled(automation) for automation in automations)


def _scheduled(automation: dict[str, Any]) -> bool:
    state = automation.get("state")
    if isinstance(state, str) and state:
        enabled = state.upper() == "ACTIVE"  # the lifecycle state wins over deprecated ``enabled``
    else:
        enabled = bool(automation.get("enabled"))
    trigger = automation.get("trigger") or {}
    return enabled and trigger.get("type") != "event"


async def tick(manager: "WorkspaceManager") -> None:
    """One maintenance pass. Each step runs even when an earlier one fails."""
    steps = (
        ("stop workspaces without access", manager.stop_revoked),
        ("sweep orphaned containers", manager.sweep_orphans),
        ("reconcile running workspaces", manager.reconcile),
        ("stop idle workspaces", lambda: stop_idle(manager)),
    )
    for name, step in steps:
        try:
            await step()
        except Exception:
            log.exception("Workspace maintenance step failed: %s", name)


async def run_idle_loop(manager: "WorkspaceManager", interval_s: float = TICK_INTERVAL_S) -> None:
    """Run ``tick`` every ``interval_s`` until cancelled; log failures and keep going."""
    while True:
        await asyncio.sleep(interval_s)
        try:
            await tick(manager)
        except Exception:
            log.exception("Workspace maintenance tick failed")
