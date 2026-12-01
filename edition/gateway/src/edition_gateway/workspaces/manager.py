"""Per-person workspaces: one per (user, org), started on demand.

``Workspace.status`` moves stopped -> starting -> running, and back to stopped (idle, access
revoked, a dead container) or to error (a failed start). Every transition is a compare-and-set
on the row, so concurrent callers, in one gateway process or several, agree on a single starter:

- ``ensure_running`` claims ``stopped|error -> starting``; a ``starting`` row older than
  ``workspace_start_timeout_s`` counts as ``error``. Callers that lose the claim poll the row.
- The claim's timestamp fences the start: when someone stops, resets or deletes the workspace
  meanwhile, the start never marks it running and stops what it started.
- A ``running`` row whose container is not running (a host reboot, ``docker rm``) becomes
  ``stopped`` before the claim, so ``ensure_running`` recovers it.

Messages of the errors raised here, and ``Workspace.error``, never contain a secret.
"""

import asyncio
import json
import logging
from collections.abc import Callable, Iterable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic

import httpx
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Org, OrgMember, User, Workspace
from ..identity import clock
from ..identity.clock import as_utc
from ..security.crypto import Crypto
from ..settings import EditionSettings
from . import llm_setup
from .driver import WorkspaceDriver
from .keys import issue_workspace_secrets, llm_key, session_key, webhook_token

log = logging.getLogger("edition.workspaces")

DbFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]

POLL_INTERVAL_S = 1.0
TOUCH_INTERVAL_S = 60.0
REAPPLY_CONCURRENCY = 4
PURGE_CONCURRENCY = 4
HTTP_TIMEOUT_S = 10.0
READY_PATHS = ("/alive", "/api/automation/health")

START_FAILED = "The workspace could not be started"
START_TIMED_OUT = "The workspace did not become ready in time"
LLM_SETUP_FAILED = "The workspace's LLM settings could not be applied"
STOPPED_WHILE_STARTING = "The workspace was stopped while it was starting"
ACCESS_REVOKED = "This person can no longer use this workspace"


class WorkspaceError(Exception):
    """Base class; the message is safe to show to the person."""


class WorkspaceNotFoundError(WorkspaceError, LookupError):
    pass


class WorkspaceStartError(WorkspaceError):
    pass


class WorkspaceAccessError(WorkspaceStartError):
    """The workspace's person may no longer act in its org."""


class _Superseded(Exception):
    """This start lost its claim on the row."""


@dataclass(frozen=True)
class WorkspaceState:
    status: str
    error: str | None


def can_use(user: User, org: Org, member: OrgMember | None) -> bool:
    """Whether the person may act in the org, as ``rbac/identity.py`` decides: an active person
    in an active org with an active membership, or with none as an instance admin."""
    if user.status != "active" or org.status != "active":
        return False
    return member.status == "active" if member is not None else user.is_instance_admin


class WorkspaceManager:
    def __init__(
        self,
        db_factory: DbFactory,
        driver: WorkspaceDriver,
        settings: EditionSettings,
        crypto: Crypto,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.driver = driver
        self.settings = settings
        self._db = db_factory
        self._crypto = crypto
        self._transport = transport
        self._http: httpx.AsyncClient | None = None
        self._starts: set[asyncio.Task] = set()
        self._touched: dict[str, float] = {}
        self.poll_interval_s = POLL_INTERVAL_S
        self.reapply_concurrency = REAPPLY_CONCURRENCY

    @property
    def http(self) -> httpx.AsyncClient:
        """Client for workspace ingress calls: never through an HTTP proxy, no redirects."""
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(
                transport=self._transport, timeout=HTTP_TIMEOUT_S, trust_env=False
            )
        return self._http

    async def aclose(self) -> None:
        """Cancel starts in flight (their rows go stale and are claimed again) and close HTTP."""
        tasks = list(self._starts)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    # --- what a workspace gets ------------------------------------------------------------

    @property
    def llm_base_url(self) -> str:
        return f"http://{self.settings.internal_hostname}:{self.settings.internal_port}/llm"

    def workspace_headers(self, ws: Workspace) -> dict[str, str]:
        return {"X-Session-API-Key": session_key(self._crypto, ws)}

    def environment(self, ws: Workspace) -> dict[str, str]:
        key = session_key(self._crypto, ws)
        internal = f"http://{self.settings.internal_hostname}:{self.settings.internal_port}"
        headers = {"X-Edition-Webhook-Token": webhook_token(self._crypto, ws)}
        # Phase 1 sets no AUTOMATION_BASE_URL. The 1.47.0 image ignores LOCAL_BACKEND_API_KEY
        # alone, so the key also goes to OH_SESSION_API_KEYS_0. The image's own env carries a
        # PostHog key that its entrypoint exports to the Agent Server and automation whatever
        # the do-not-track flags say; blanking it keeps every workspace process key-free.
        return {
            "OH_SESSION_API_KEYS_0": key,
            "LOCAL_BACKEND_API_KEY": key,
            "OH_WEBHOOKS_0_BASE_URL": f"{internal}/internal/workspaces/{ws.id}/webhooks",
            "OH_WEBHOOKS_0_HEADERS": json.dumps(headers, separators=(",", ":")),
            "DO_NOT_TRACK": "1",
            "VITE_DO_NOT_TRACK": "1",
            "VITE_POSTHOG_API_KEY": "",
            "OH_ENABLE_VSCODE": "true",
        }

    # --- records --------------------------------------------------------------------------

    async def get(self, ws_id: str) -> Workspace | None:
        async with self._db() as db:
            return await db.get(Workspace, ws_id)

    async def _require(self, ws_id: str) -> Workspace:
        ws = await self.get(ws_id)
        if ws is None:
            raise WorkspaceNotFoundError("Workspace not found")
        return ws

    async def _find(self, user_id: str, org_id: str) -> Workspace | None:
        async with self._db() as db:
            result = await db.execute(
                select(Workspace).where(Workspace.user_id == user_id, Workspace.org_id == org_id)
            )
            return result.scalar_one_or_none()

    async def get_or_create(self, user: User, org: Org) -> Workspace:
        """The person's workspace in ``org``, created (stopped, with its keys) when missing."""
        found = await self._find(user.id, org.id)
        if found is not None:
            return found
        ws = Workspace(
            user_id=user.id, org_id=org.id, status="stopped", status_changed_at=clock.utcnow()
        )
        issue_workspace_secrets(self._crypto, ws)
        try:
            async with self._db() as db:
                db.add(ws)
        except IntegrityError:
            # Created concurrently: the unique (user_id, org_id) row wins.
            found = await self._find(user.id, org.id)
            if found is None:
                raise
            return found
        return ws

    async def status(self, ws_id: str) -> WorkspaceState | None:
        ws = await self.get(ws_id)
        if ws is None:
            return None
        if ws.status == "starting" and self._stale(ws):
            return WorkspaceState("error", START_TIMED_OUT)
        return WorkspaceState(ws.status, ws.error)

    async def running_workspaces(self) -> list[Workspace]:
        async with self._db() as db:
            result = await db.execute(select(Workspace).where(Workspace.status == "running"))
            return list(result.scalars())

    async def touch(self, ws_id: str) -> None:
        """Record activity; at most one database write per workspace per minute."""
        now = monotonic()
        last = self._touched.get(ws_id)
        if last is not None and now - last < TOUCH_INTERVAL_S:
            return
        self._touched[ws_id] = now
        async with self._db() as db:
            await db.execute(
                update(Workspace).where(Workspace.id == ws_id).values(last_active_at=clock.utcnow())
            )

    # --- starting -------------------------------------------------------------------------

    async def ensure_running(self, ws_id: str) -> None:
        """Return once the workspace runs; start it when needed. Raises ``WorkspaceStartError``
        (``WorkspaceAccessError`` when its person lost access) and ``WorkspaceNotFoundError``."""
        deadline = monotonic() + 3 * self.settings.workspace_start_timeout_s
        while True:
            ws = await self._require(ws_id)
            if ws.status == "running":
                if await self.driver.status(ws) == "running":
                    return
                # The row outlived its container: mark it stopped, then claim it like any other.
                await self._transition(ws, "stopped")
                continue
            if not await self._may_use(ws):
                raise WorkspaceAccessError(ACCESS_REVOKED)
            stamp = await self._claim(ws_id)
            if stamp is not None:
                await self._start(ws_id, stamp)
                return
            if await self._wait_for_other_start(ws_id, deadline):
                return

    async def _claim(self, ws_id: str) -> datetime | None:
        now = clock.utcnow()
        stale = now - timedelta(seconds=self.settings.workspace_start_timeout_s)
        claimable = or_(
            Workspace.status.in_(("stopped", "error")),
            and_(
                Workspace.status == "starting",
                or_(Workspace.status_changed_at.is_(None), Workspace.status_changed_at < stale),
            ),
        )
        async with self._db() as db:
            result = await db.execute(
                update(Workspace)
                .where(Workspace.id == ws_id, claimable)
                .values(status="starting", status_changed_at=now, error=None)
            )
        return now if result.rowcount == 1 else None

    async def _wait_for_other_start(self, ws_id: str, deadline: float) -> bool:
        """Poll while another caller starts the workspace: True once it runs, False when it can
        be claimed again (stopped, or that start went stale)."""
        while True:
            if monotonic() > deadline:
                raise WorkspaceStartError(START_TIMED_OUT)
            await asyncio.sleep(self.poll_interval_s)
            ws = await self._require(ws_id)
            if ws.status == "running":
                return True
            if ws.status == "error":
                raise WorkspaceStartError(ws.error or START_FAILED)
            if ws.status == "stopped" or self._stale(ws):
                return False

    async def _start(self, ws_id: str, stamp: datetime) -> None:
        # A task of its own, so a caller that goes away (a closed request) does not abort it.
        task = asyncio.create_task(self._run_start(ws_id, stamp), name=f"edition-start-{ws_id}")
        self._starts.add(task)
        task.add_done_callback(self._start_done)
        await asyncio.shield(task)

    def _start_done(self, task: asyncio.Task) -> None:
        self._starts.discard(task)
        if not task.cancelled():
            task.exception()  # retrieved here when no caller is left to await it

    async def _run_start(self, ws_id: str, stamp: datetime) -> None:
        try:
            async with asyncio.timeout(self.settings.workspace_start_timeout_s):
                ws = await self._require(ws_id)
                container_ref = await self.driver.start(ws, self.environment(ws))
                ingress = await self.driver.ingress_url(ws)
                await self._wait_ready(ws_id, stamp, ingress, self.workspace_headers(ws))
                await self._apply_llm(ws, ingress)
        except _Superseded:
            await self._after_superseded(ws_id)
            raise WorkspaceStartError(STOPPED_WHILE_STARTING) from None
        except TimeoutError:
            log.warning("Workspace %s did not become ready in time", ws_id)
            await self._fail(ws_id, stamp, START_TIMED_OUT)
        except llm_setup.LlmSetupError:
            log.exception("Workspace %s started but its LLM setup failed", ws_id)
            await self._fail(ws_id, stamp, LLM_SETUP_FAILED)
        except WorkspaceError:
            raise
        except Exception:
            log.exception("Workspace %s failed to start", ws_id)
            await self._fail(ws_id, stamp, START_FAILED)
        else:
            if not await self._finish(ws_id, stamp, container_ref):
                await self._after_superseded(ws_id)
                raise WorkspaceStartError(STOPPED_WHILE_STARTING)
            log.info("Workspace %s is running", ws_id)

    async def _wait_ready(
        self, ws_id: str, stamp: datetime, ingress: str, headers: dict[str, str]
    ) -> None:
        base = ingress.rstrip("/")
        for path in READY_PATHS:
            while True:
                try:
                    response = await self.http.get(base + path, headers=headers)
                    if response.status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if not await self._still_starting(ws_id, stamp):
                    raise _Superseded
                await asyncio.sleep(self.poll_interval_s)

    async def _apply_llm(self, ws: Workspace, ingress: str | None = None) -> None:
        await llm_setup.apply(
            self.http,
            ingress or await self.driver.ingress_url(ws),
            session_key=session_key(self._crypto, ws),
            llm_key=llm_key(self._crypto, ws),
            llm_base_url=self.llm_base_url,
        )

    def _fenced(self, ws_id: str, stamp: datetime):
        return (
            Workspace.id == ws_id,
            Workspace.status == "starting",
            Workspace.status_changed_at == stamp,
        )

    async def _still_starting(self, ws_id: str, stamp: datetime) -> bool:
        ws = await self.get(ws_id)
        return ws is not None and ws.status == "starting" and as_utc(ws.status_changed_at) == stamp

    async def _finish(self, ws_id: str, stamp: datetime, container_ref: str) -> bool:
        now = clock.utcnow()
        async with self._db() as db:
            result = await db.execute(
                update(Workspace)
                .where(*self._fenced(ws_id, stamp))
                .values(
                    status="running",
                    status_changed_at=now,
                    container_ref=container_ref,
                    last_active_at=now,
                    error=None,
                )
            )
        return result.rowcount == 1

    async def _fail(self, ws_id: str, stamp: datetime, message: str) -> None:
        async with self._db() as db:
            await db.execute(
                update(Workspace)
                .where(*self._fenced(ws_id, stamp))
                .values(status="error", status_changed_at=clock.utcnow(), error=message)
            )
        raise WorkspaceStartError(message) from None

    async def _after_superseded(self, ws_id: str) -> None:
        """Someone stopped, reset or deleted the workspace while this start ran."""
        ws = await self.get(ws_id)
        try:
            if ws is None:
                # Deleted with its org: drop what this start created, but never the volumes.
                kept = await self.driver.remove_by_id(ws_id, keep_volumes=True)
                if kept:
                    log.warning("Workspace %s was deleted while starting; kept %s", ws_id, kept)
            elif ws.status == "stopped":
                await self.driver.stop(ws)
        except Exception:
            log.exception("Could not clean up the superseded start of workspace %s", ws_id)

    def _stale(self, ws: Workspace) -> bool:
        changed = as_utc(ws.status_changed_at)
        limit = timedelta(seconds=self.settings.workspace_start_timeout_s)
        return changed is None or changed < clock.utcnow() - limit

    async def _may_use(self, ws: Workspace) -> bool:
        async with self._db() as db:
            user = await db.get(User, ws.user_id)
            org = await db.get(Org, ws.org_id)
            member = await db.get(OrgMember, (ws.org_id, ws.user_id))
        return user is not None and org is not None and can_use(user, org, member)

    async def _transition(self, ws: Workspace, status: str) -> bool:
        """Set ``status`` unless the row changed since ``ws`` was read."""
        observed = (
            Workspace.status_changed_at.is_(None)
            if ws.status_changed_at is None
            else Workspace.status_changed_at == ws.status_changed_at
        )
        async with self._db() as db:
            result = await db.execute(
                update(Workspace)
                .where(Workspace.id == ws.id, Workspace.status == ws.status, observed)
                .values(status=status, status_changed_at=clock.utcnow())
            )
        return result.rowcount == 1

    # --- stopping, resetting, removing ----------------------------------------------------

    async def stop(self, ws: Workspace) -> bool:
        """Stop the container of ``ws`` (as read) and mark the row stopped, unless the row has
        changed since. The container, network and volumes stay."""
        await self.driver.stop(ws)
        return await self._transition(ws, "stopped")

    async def reset(self, ws_id: str) -> None:
        """Rotate the workspace's keys and recreate its container on the same volumes."""
        ws = await self._require(ws_id)
        await self.driver.remove(ws, keep_volumes=True)
        async with self._db() as db:
            row = await db.get(Workspace, ws_id)
            if row is None:
                raise WorkspaceNotFoundError("Workspace not found")
            issue_workspace_secrets(self._crypto, row)
            row.status = "stopped"
            row.status_changed_at = clock.utcnow()
            row.container_ref = None
            row.error = None
        log.info("Reset workspace %s: keys rotated, container recreated", ws_id)
        await self.ensure_running(ws_id)

    async def reapply_llm_for_org(self, org_id: str) -> None:
        """Re-apply the LLM setup in the org's running workspaces. Failures are logged."""
        async with self._db() as db:
            result = await db.execute(
                select(Workspace).where(Workspace.org_id == org_id, Workspace.status == "running")
            )
            workspaces = list(result.scalars())
        limit = asyncio.Semaphore(self.reapply_concurrency)

        async def reapply(ws: Workspace) -> None:
            async with limit:
                try:
                    await self._apply_llm(ws)
                except Exception:
                    log.exception("Could not re-apply the LLM setup of workspace %s", ws.id)

        await asyncio.gather(*(reapply(ws) for ws in workspaces))

    async def stop_revoked(self, org_id: str | None = None) -> list[str]:
        """Stop running or starting workspaces whose person may no longer act in their org
        (suspended person, membership gone or suspended, suspended org). Rows and volumes stay,
        so restoring access restores the workspace."""
        query = (
            select(Workspace, User, Org, OrgMember)
            .join(User, User.id == Workspace.user_id)
            .join(Org, Org.id == Workspace.org_id)
            .outerjoin(
                OrgMember,
                and_(OrgMember.org_id == Workspace.org_id, OrgMember.user_id == Workspace.user_id),
            )
            .where(Workspace.status.in_(("running", "starting")))
        )
        if org_id is not None:
            query = query.where(Workspace.org_id == org_id)
        async with self._db() as db:
            rows = (await db.execute(query)).all()
        stopped = []
        for ws, user, org, member in rows:
            if can_use(user, org, member):
                continue
            try:
                if await self.stop(ws):
                    log.info("Stopped workspace %s: its person lost access", ws.id)
                    stopped.append(ws.id)
            except Exception:
                log.exception("Could not stop workspace %s after access was revoked", ws.id)
        return stopped

    async def sweep_orphans(self) -> list[str]:
        """Remove managed containers and networks whose workspace has no row. Their volumes stay
        (a gateway pointed at the wrong database must never delete people's data) and are
        logged."""
        # Docker first, rows second: a row always exists before its container, so a workspace
        # created in between is never taken for an orphan.
        managed = await self.driver.managed_workspace_ids()
        if not managed:
            return []
        async with self._db() as db:
            result = await db.execute(select(Workspace.id).where(Workspace.id.in_(managed)))
            known = set(result.scalars())
        swept = []
        for ws_id in sorted(managed - known):
            try:
                kept = await self.driver.remove_by_id(ws_id, keep_volumes=True)
            except Exception:
                log.exception("Could not remove orphaned workspace %s", ws_id)
                continue
            log.warning(
                "Removed the container and network of workspace %s, which has no row; "
                "kept its volumes: %s",
                ws_id,
                ", ".join(kept) or "none",
            )
            swept.append(ws_id)
        return swept

    async def reconcile(self) -> list[str]:
        """Mark running rows whose container is not running as stopped."""
        fixed = []
        for ws in await self.running_workspaces():
            try:
                if await self.driver.status(ws) != "running" and await self._transition(
                    ws, "stopped"
                ):
                    log.info("Workspace %s had no running container; marked stopped", ws.id)
                    fixed.append(ws.id)
            except Exception:
                log.exception("Could not check the container of workspace %s", ws.id)
        return fixed

    async def purge(self, workspace_ids: Iterable[str]) -> None:
        """Remove the containers, networks and volumes of workspaces whose rows were deleted."""
        limit = asyncio.Semaphore(PURGE_CONCURRENCY)

        async def purge_one(ws_id: str) -> None:
            async with limit:
                try:
                    await self.driver.remove_by_id(ws_id, keep_volumes=False)
                except Exception:
                    log.exception("Could not remove workspace %s", ws_id)
                self._touched.pop(ws_id, None)

        await asyncio.gather(*(purge_one(ws_id) for ws_id in workspace_ids))
