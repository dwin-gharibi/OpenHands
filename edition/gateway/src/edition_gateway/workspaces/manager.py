"""Per-person workspaces: one per (user, org), started on demand.

``Workspace.status`` moves stopped -> starting -> running, and back to stopped (idle, access
revoked, a dead container) or to error (a failed start). Every transition is a compare-and-set
on the row, so concurrent callers, in one gateway process or several, agree on a single starter:

- ``ensure_running`` claims ``stopped|error -> starting``. A ``starting`` row counts as stale,
  and so claimable, once it is older than the start budget plus a grace
  (``workspace_start_timeout_s + STALE_GRACE_S``). Callers that lose the claim poll the row.
  ``reset`` claims the same way from any state.
- The claim's timestamp fences the start: when someone stops, resets or deletes the workspace
  meanwhile, or its person loses access (re-checked in the final write), the start never marks it
  running and stops what it started.
- Stopping is compare-and-set first, container second: a stop that loses the race never touches
  a container someone else is starting. Within this process, a lock per workspace also orders
  container actions against claims, LLM setup and the final write.
- A ``running`` row whose container is not running (a host reboot, ``docker rm``) becomes
  ``stopped`` before the claim, so ``ensure_running`` recovers it. The maintenance tick stops
  containers that run although their row says they should not.

Messages of the errors raised here, ``Workspace.error`` and the log lines never contain a
workspace secret.
"""

import asyncio
import json
import logging
from collections.abc import Callable, Iterable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from time import monotonic
from typing import Any, Literal, NoReturn

import httpx
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from ..db.models import Org, OrgMember, User, Workspace
from ..identity import clock
from ..identity.clock import as_utc
from ..security.crypto import Crypto
from ..settings import EditionSettings
from . import llm_setup
from .driver import WorkspaceDriver
from .http_client import KeepNoCookies
from .keys import issue_workspace_secrets, llm_key, session_key, webhook_token

log = logging.getLogger("edition.workspaces")

DbFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]

POLL_INTERVAL_S = 1.0
TOUCH_INTERVAL_S = 60.0
# A starting row becomes claimable again only this long after the start budget, so callers that
# lost the claim never re-claim while the winner's own timeout is still firing.
STALE_GRACE_S = 30.0
# A failed start's container may run this long, so an immediate retry can reuse it.
ERROR_GRACE_S = 120.0
REAPPLY_CONCURRENCY = 4
STOP_CONCURRENCY = 4
PURGE_CONCURRENCY = 4
HTTP_TIMEOUT_S = 10.0
READY_PATHS = ("/alive", "/api/automation/health")
KEY_COLUMNS = (
    "session_key_enc",
    "llm_key_enc",
    "llm_key_hash",
    "webhook_token_enc",
    "webhook_token_hash",
)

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
    # When the workspace entered this status (UTC); for a failed start, when it failed.
    since: datetime | None = field(default=None, compare=False)


def can_use(user: User, org: Org, member: OrgMember | None) -> bool:
    """Whether the person may act in the org, as ``rbac/identity.py`` decides: an active person
    in an active org with an active membership, or with none as an instance admin."""
    if user.status != "active" or org.status != "active":
        return False
    return member.status == "active" if member is not None else user.is_instance_admin


def _usable(ws_id: str) -> Any:
    """``ws_id`` when its person may act in its org (``can_use``, in SQL), else nothing."""
    w = aliased(Workspace)
    return (
        select(w.id)
        .join(User, User.id == w.user_id)
        .join(Org, Org.id == w.org_id)
        .outerjoin(OrgMember, and_(OrgMember.org_id == w.org_id, OrgMember.user_id == w.user_id))
        .where(
            w.id == ws_id,
            User.status == "active",
            Org.status == "active",
            or_(
                OrgMember.status == "active",
                and_(OrgMember.user_id.is_(None), User.is_instance_admin.is_(True)),
            ),
        )
    )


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
        self._starting: dict[asyncio.Task, str] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._touched: dict[str, float] = {}
        self.poll_interval_s = POLL_INTERVAL_S
        self.reapply_concurrency = REAPPLY_CONCURRENCY
        self.stop_concurrency = STOP_CONCURRENCY

    @property
    def http(self) -> httpx.AsyncClient:
        """Client for workspace ingress calls: never through an HTTP proxy, no redirects, no
        cookies kept from one workspace for the next."""
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(
                transport=self._transport,
                timeout=HTTP_TIMEOUT_S,
                trust_env=False,
                cookies=KeepNoCookies(),
            )
        return self._http

    async def aclose(self) -> None:
        """Cancel starts in flight (their rows go stale and are claimed again) and close HTTP."""
        tasks = list(self._starting)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def _lock(self, ws_id: str) -> asyncio.Lock:
        return self._locks.setdefault(ws_id, asyncio.Lock())

    def _describe(self, exc: BaseException, ws: Workspace | None) -> str:
        """``Type: message`` for logs, with the workspace's three secrets redacted."""
        text = f"{type(exc).__name__}: {exc}"
        if ws is not None:
            for reveal in (session_key, llm_key, webhook_token):
                try:
                    secret = reveal(self._crypto, ws)
                except ValueError:
                    continue
                text = text.replace(secret, "[redacted]")
        return text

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
            # The editor runs only where the gateway serves it (``settings.editor_enabled``).
            "OH_ENABLE_VSCODE": "true" if self.settings.editor_enabled else "false",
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
        since = as_utc(ws.status_changed_at)
        if ws.status == "starting" and self._stale(ws):
            return WorkspaceState("error", START_TIMED_OUT, since)
        return WorkspaceState(ws.status, ws.error, since)

    async def running_workspaces(self) -> list[Workspace]:
        async with self._db() as db:
            result = await db.execute(select(Workspace).where(Workspace.status == "running"))
            return list(result.scalars())

    async def list_running(self) -> set[str] | None:
        """Ids of this installation's running containers; None when Docker cannot be asked."""
        try:
            return await self.driver.running_workspace_ids()
        except Exception as exc:
            log.error("Could not list running workspace containers: %s", self._describe(exc, None))
            return None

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
        deadline = monotonic() + 3 * self._start_window().total_seconds()
        while True:
            ws = await self._require(ws_id)
            if ws.status == "running":
                if await self._container_running(ws):
                    return
                # The row outlived its container: mark it stopped, then claim it like any other.
                await self._transition(ws, "stopped")
                continue
            if not await self._may_use(ws):
                raise WorkspaceAccessError(ACCESS_REVOKED)
            async with self._lock(ws_id):
                stamp = await self._claim(ws_id)
                task = self._spawn(ws_id, stamp) if stamp is not None else None
            if task is not None:
                await asyncio.shield(task)
                return
            if await self._wait_for_other_start(ws_id, deadline):
                return

    async def _container_running(self, ws: Workspace) -> bool:
        """Whether the workspace's container runs; if so, re-join the gateway to it (Docker mode,
        e.g. after the gateway container was recreated)."""
        try:
            if await self.driver.status(ws) != "running":
                return False
            await self.driver.attach(ws)
            return True
        except Exception as exc:
            log.error(
                "Could not check the container of workspace %s: %s",
                ws.id,
                self._describe(exc, ws),
            )
            raise WorkspaceStartError(START_FAILED) from None

    def _start_window(self) -> timedelta:
        return timedelta(seconds=self.settings.workspace_start_timeout_s + STALE_GRACE_S)

    async def _claim(self, ws_id: str, *, force: bool = False) -> datetime | None:
        """``-> starting`` with a new stamp; from any state when ``force`` (a reset)."""
        now = clock.utcnow()
        conditions = [Workspace.id == ws_id]
        if not force:
            stale = now - self._start_window()
            conditions.append(
                or_(
                    Workspace.status.in_(("stopped", "error")),
                    and_(
                        Workspace.status == "starting",
                        or_(
                            Workspace.status_changed_at.is_(None),
                            Workspace.status_changed_at < stale,
                        ),
                    ),
                )
            )
        async with self._db() as db:
            result = await db.execute(
                update(Workspace)
                .where(*conditions)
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

    def _spawn(self, ws_id: str, stamp: datetime, *, rotate: bool = False) -> asyncio.Task:
        # A task of its own, so a caller that goes away (a closed request) does not abort it.
        task = asyncio.create_task(
            self._run_start(ws_id, stamp, rotate=rotate), name=f"edition-start-{ws_id}"
        )
        self._starting[task] = ws_id
        task.add_done_callback(self._start_done)
        return task

    def _start_done(self, task: asyncio.Task) -> None:
        self._starting.pop(task, None)
        if not task.cancelled():
            task.exception()  # retrieved here when no caller is left to await it

    async def _run_start(self, ws_id: str, stamp: datetime, *, rotate: bool = False) -> None:
        ws: Workspace | None = None
        try:
            async with asyncio.timeout(self.settings.workspace_start_timeout_s):
                if rotate:
                    await self._rotate_keys(ws_id, stamp)
                    await self.driver.remove_by_id(ws_id, keep_volumes=True)
                ws = await self._require(ws_id)
                container_ref = await self.driver.start(ws, self.environment(ws))
                ingress = await self.driver.ingress_url(ws)
                await self._wait_ready(ws_id, stamp, ingress, self.workspace_headers(ws))
                # Under the lock, no stop, reset or re-apply in this process interleaves with
                # the LLM setup and the final write.
                async with self._lock(ws_id):
                    if not await self._still_starting(ws_id, stamp):
                        raise _Superseded
                    await self._apply_llm(ws, ingress)
                    outcome = await self._finish(ws_id, stamp, container_ref)
                    if outcome == "superseded":
                        raise _Superseded
                    if outcome == "revoked":
                        if not await self._fenced_update(
                            ws_id, stamp, status="stopped", status_changed_at=clock.utcnow()
                        ):
                            raise _Superseded
                        await self._stop_container(ws)
                        raise WorkspaceAccessError(ACCESS_REVOKED)
        except _Superseded:
            await self._after_superseded(ws_id)
            raise WorkspaceStartError(STOPPED_WHILE_STARTING) from None
        except TimeoutError:
            log.warning("Workspace %s did not become ready in time", ws_id)
            await self._fail(ws_id, stamp, START_TIMED_OUT)
        except llm_setup.LlmSetupError as exc:
            log.error(
                "Workspace %s started but its LLM setup failed: %s",
                ws_id,
                self._describe(exc, ws),
            )
            await self._fail(ws_id, stamp, LLM_SETUP_FAILED)
        except WorkspaceError:
            raise
        except Exception as exc:
            log.error("Workspace %s failed to start: %s", ws_id, self._describe(exc, ws))
            await self._fail(ws_id, stamp, START_FAILED)
        else:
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

    def _fenced(self, ws_id: str, stamp: datetime) -> tuple:
        return (
            Workspace.id == ws_id,
            Workspace.status == "starting",
            Workspace.status_changed_at == stamp,
        )

    async def _fenced_update(self, ws_id: str, stamp: datetime, *also: Any, **values: Any) -> bool:
        """Write ``values`` only while this start still owns the row."""
        async with self._db() as db:
            result = await db.execute(
                update(Workspace).where(*self._fenced(ws_id, stamp), *also).values(**values)
            )
        return result.rowcount == 1

    async def _still_starting(self, ws_id: str, stamp: datetime) -> bool:
        ws = await self.get(ws_id)
        return ws is not None and ws.status == "starting" and as_utc(ws.status_changed_at) == stamp

    async def _rotate_keys(self, ws_id: str, stamp: datetime) -> None:
        fresh = Workspace()
        issue_workspace_secrets(self._crypto, fresh)
        keys = {column: getattr(fresh, column) for column in KEY_COLUMNS}
        if not await self._fenced_update(ws_id, stamp, container_ref=None, **keys):
            raise _Superseded
        log.info("Rotated the keys of workspace %s", ws_id)

    async def _finish(
        self, ws_id: str, stamp: datetime, container_ref: str
    ) -> Literal["running", "revoked", "superseded"]:
        now = clock.utcnow()
        # Access is re-checked in the same statement: someone suspended or removed meanwhile
        # never gets a running workspace.
        if await self._fenced_update(
            ws_id,
            stamp,
            Workspace.id.in_(_usable(ws_id)),
            status="running",
            status_changed_at=now,
            container_ref=container_ref,
            last_active_at=now,
            error=None,
        ):
            return "running"
        return "revoked" if await self._still_starting(ws_id, stamp) else "superseded"

    async def _fail(self, ws_id: str, stamp: datetime, message: str) -> NoReturn:
        if await self._fenced_update(
            ws_id, stamp, status="error", status_changed_at=clock.utcnow(), error=message
        ):
            raise WorkspaceStartError(message) from None
        # Someone stopped, reset or deleted it meanwhile: the row is theirs, the container ours.
        await self._after_superseded(ws_id)
        raise WorkspaceStartError(STOPPED_WHILE_STARTING) from None

    async def _after_superseded(self, ws_id: str) -> None:
        """Someone stopped, reset or deleted the workspace while this start ran."""
        async with self._lock(ws_id):
            ws = await self.get(ws_id)
            try:
                if ws is None:
                    # Deleted with its org: drop what this start created, but never the volumes.
                    kept = await self.driver.remove_by_id(ws_id, keep_volumes=True)
                    if kept:
                        log.warning("Workspace %s was deleted while starting; kept %s", ws_id, kept)
                elif ws.status == "stopped":
                    await self.driver.stop(ws)
            except Exception as exc:
                log.error(
                    "Could not clean up the superseded start of workspace %s: %s",
                    ws_id,
                    self._describe(exc, ws),
                )

    def _stale(self, ws: Workspace) -> bool:
        changed = as_utc(ws.status_changed_at)
        return changed is None or changed < clock.utcnow() - self._start_window()

    def _should_not_run(self, ws: Workspace) -> bool:
        """Whether a running container contradicts the row: stopped, a stale start, or a failed
        start older than ``ERROR_GRACE_S``."""
        if ws.status == "stopped":
            return True
        if ws.status == "starting":
            return self._stale(ws)
        if ws.status == "error":
            changed = as_utc(ws.status_changed_at)
            grace = timedelta(seconds=ERROR_GRACE_S)
            return changed is None or changed < clock.utcnow() - grace
        return False

    async def _may_use(self, ws: Workspace) -> bool:
        async with self._db() as db:
            user = await db.get(User, ws.user_id)
            org = await db.get(Org, ws.org_id)
            member = await db.get(OrgMember, (ws.org_id, ws.user_id))
        return user is not None and org is not None and can_use(user, org, member)

    async def _transition(
        self, ws: Workspace, status: str, *, idle_before: datetime | None = None
    ) -> bool:
        """Set ``status`` unless the row changed since ``ws`` was read. With ``idle_before``,
        also unless activity was recorded after that time."""
        observed = (
            Workspace.status_changed_at.is_(None)
            if ws.status_changed_at is None
            else Workspace.status_changed_at == ws.status_changed_at
        )
        conditions = [Workspace.id == ws.id, Workspace.status == ws.status, observed]
        if idle_before is not None:
            conditions.append(
                or_(Workspace.last_active_at.is_(None), Workspace.last_active_at <= idle_before)
            )
        async with self._db() as db:
            result = await db.execute(
                update(Workspace)
                .where(*conditions)
                .values(status=status, status_changed_at=clock.utcnow())
            )
        return result.rowcount == 1

    # --- stopping, resetting, removing ----------------------------------------------------

    async def stop(self, ws: Workspace, *, idle_before: datetime | None = None) -> bool:
        """Mark ``ws`` (as read) stopped, then stop its container. Compare-and-set first: when
        the row changed since it was read (or, with ``idle_before``, saw activity after that
        time), nothing happens and the result is False. The container, network and volumes
        stay."""
        async with self._lock(ws.id):
            if not await self._transition(ws, "stopped", idle_before=idle_before):
                return False
            await self._stop_container(ws)
        return True

    async def _stop_container(self, ws: Workspace) -> None:
        try:
            await self.driver.stop(ws)
        except Exception as exc:
            # The row says stopped; the next maintenance tick stops the container.
            log.error(
                "Could not stop the container of workspace %s: %s", ws.id, self._describe(exc, ws)
            )

    async def reset(self, ws_id: str) -> None:
        """Rotate the workspace's keys and recreate its container on the same volumes. It claims
        the row like a start, from any state, so a start in flight is fenced out."""
        ws = await self._require(ws_id)
        if not await self._may_use(ws):
            raise WorkspaceAccessError(ACCESS_REVOKED)
        async with self._lock(ws_id):
            stamp = await self._claim(ws_id, force=True)
            if stamp is None:
                raise WorkspaceNotFoundError("Workspace not found")
            task = self._spawn(ws_id, stamp, rotate=True)
        await asyncio.shield(task)

    async def reapply_llm_for_org(self, org_id: str) -> None:
        """Re-apply the LLM setup in the org's running workspaces. Failures are logged."""
        async with self._db() as db:
            result = await db.execute(
                select(Workspace.id).where(
                    Workspace.org_id == org_id, Workspace.status == "running"
                )
            )
            ws_ids = list(result.scalars())
        limit = asyncio.Semaphore(self.reapply_concurrency)

        async def reapply(ws_id: str) -> None:
            async with limit, self._lock(ws_id):
                ws = await self.get(ws_id)  # the current keys, read under the lock
                if ws is None or ws.status != "running":
                    return
                try:
                    await self._apply_llm(ws)
                except Exception as exc:
                    log.error(
                        "Could not re-apply the LLM setup of workspace %s: %s",
                        ws_id,
                        self._describe(exc, ws),
                    )

        await asyncio.gather(*(reapply(ws_id) for ws_id in ws_ids))

    async def stop_revoked(
        self, org_id: str | None = None, *, running_ids: set[str] | None = None
    ) -> list[str]:
        """Stop the workspaces of people who may no longer act in their org (suspended person,
        membership gone or suspended, suspended org): running or starting ones, and failed ones
        whose container still runs. Rows and volumes stay, so restoring access restores the
        workspace. ``running_ids`` is a listing of running containers to reuse."""
        if running_ids is None:
            running_ids = await self.list_running() or set()
        query = (
            select(Workspace, User, Org, OrgMember)
            .join(User, User.id == Workspace.user_id)
            .join(Org, Org.id == Workspace.org_id)
            .outerjoin(
                OrgMember,
                and_(OrgMember.org_id == Workspace.org_id, OrgMember.user_id == Workspace.user_id),
            )
            .where(
                or_(
                    Workspace.status.in_(("running", "starting")),
                    and_(Workspace.status == "error", Workspace.id.in_(list(running_ids))),
                )
            )
        )
        if org_id is not None:
            query = query.where(Workspace.org_id == org_id)
        async with self._db() as db:
            rows = (await db.execute(query)).all()
        revoked = [ws for ws, user, org, member in rows if not can_use(user, org, member)]
        limit = asyncio.Semaphore(self.stop_concurrency)

        async def stop_one(ws: Workspace) -> str | None:
            async with limit:
                try:
                    if await self.stop(ws):
                        log.info("Stopped workspace %s: its person lost access", ws.id)
                        return ws.id
                except Exception as exc:
                    log.error(
                        "Could not stop workspace %s after access was revoked: %s",
                        ws.id,
                        self._describe(exc, ws),
                    )
                return None

        stopped = await asyncio.gather(*(stop_one(ws) for ws in revoked))
        return [ws_id for ws_id in stopped if ws_id is not None]

    async def sweep_orphans(self) -> list[str]:
        """Remove this installation's containers and networks whose workspace has no row. Their
        volumes stay (a gateway pointed at the wrong database must never delete people's data)
        and are logged."""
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
            except Exception as exc:
                log.error(
                    "Could not remove orphaned workspace %s: %s", ws_id, self._describe(exc, None)
                )
                continue
            log.warning(
                "Removed the container and network of workspace %s, which has no row; "
                "kept its volumes: %s",
                ws_id,
                ", ".join(kept) or "none",
            )
            swept.append(ws_id)
        return swept

    async def stop_strays(self, running_ids: set[str] | None = None) -> list[str]:
        """Stop containers that run although their row says they should not: stopped, a stale
        start, or a failed start older than ``ERROR_GRACE_S``. Leaks happen when a start fails
        after its container started, a timeout cannot cancel a Docker call, the gateway shuts
        down mid-start, or a container stop fails. Rowless containers are the orphan sweep's."""
        if running_ids is None:
            running_ids = await self.list_running()
        if not running_ids:
            return []
        async with self._db() as db:
            result = await db.execute(select(Workspace).where(Workspace.id.in_(running_ids)))
            candidates = [ws for ws in result.scalars() if self._should_not_run(ws)]
        stopped = []
        for candidate in candidates:
            async with self._lock(candidate.id):
                ws = await self.get(candidate.id)  # as it is now, under the lock
                starting_here = candidate.id in self._starting.values()
                if ws is None or starting_here or not self._should_not_run(ws):
                    continue
                await self._stop_container(ws)
            log.warning("Stopped the container of workspace %s: its row is %s", ws.id, ws.status)
            stopped.append(ws.id)
        return stopped

    async def reattach(self, running_ids: set[str] | None = None) -> None:
        """Re-join the gateway to every running workspace's network (Docker mode; idempotent),
        e.g. after the gateway container was recreated."""
        for ws in await self.running_workspaces():
            if running_ids is not None and ws.id not in running_ids:
                continue
            try:
                await self.driver.attach(ws)
            except Exception as exc:
                log.error(
                    "Could not re-attach the gateway to workspace %s: %s",
                    ws.id,
                    self._describe(exc, ws),
                )

    async def reconcile(self, running_ids: set[str] | None = None) -> list[str]:
        """Mark running rows whose container is not running as stopped."""
        if running_ids is None:
            running_ids = await self.list_running()
        if running_ids is None:
            return []  # Docker cannot be asked: change nothing
        fixed = []
        for ws in await self.running_workspaces():
            if ws.id in running_ids:
                continue
            try:
                # Confirm: the listing may predate a start that finished since.
                if await self.driver.status(ws) != "running" and await self._transition(
                    ws, "stopped"
                ):
                    log.info("Workspace %s had no running container; marked stopped", ws.id)
                    fixed.append(ws.id)
            except Exception as exc:
                log.error(
                    "Could not check the container of workspace %s: %s",
                    ws.id,
                    self._describe(exc, ws),
                )
        return fixed

    async def purge(self, workspace_ids: Iterable[str]) -> None:
        """Remove the containers, networks and volumes of workspaces whose rows were deleted."""
        limit = asyncio.Semaphore(PURGE_CONCURRENCY)

        async def purge_one(ws_id: str) -> None:
            async with limit, self._lock(ws_id):
                try:
                    await self.driver.remove_by_id(ws_id, keep_volumes=False)
                except Exception as exc:
                    log.error("Could not remove workspace %s: %s", ws_id, self._describe(exc, None))
                self._touched.pop(ws_id, None)

        await asyncio.gather(*(purge_one(ws_id) for ws_id in workspace_ids))
