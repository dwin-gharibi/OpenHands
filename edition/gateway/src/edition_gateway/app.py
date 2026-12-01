import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from .api import api_keys as api_keys_api
from .api import audit as audit_api
from .api import auth as auth_api
from .api import me as me_api
from .api import orgs as orgs_api
from .bootstrap import bootstrap
from .db.migrate import run_migrations_async
from .db.session import create_engine, create_sessionmaker, session_scope
from .security.crypto import Crypto
from .settings import EditionSettings, get_settings
from .web import pages as web_pages
from .workspaces import idle
from .workspaces.docker_driver import DockerWorkspaceDriver
from .workspaces.driver import WorkspaceDriver
from .workspaces.manager import WorkspaceManager


class GatewayState:
    """Shared runtime state for the public and internal apps.

    Migrations: run exactly once per state. ``__main__`` migrates before starting the
    listeners and sets ``migrated=True``; a lifespan started standalone (tests, a single
    app) migrates on first start. Both listeners share one instance, so the engine is
    reference-counted and disposed when the last lifespan ends, and the workspace maintenance
    loop runs once per process: from the first ``start()`` to the last ``stop()``.

    ``workspaces`` manages per-person workspaces. Its driver defaults to Docker (the client is
    created on first use); tests inject a fake driver and an HTTP transport for the workspace
    ingress.
    """

    def __init__(
        self,
        settings: EditionSettings,
        *,
        migrated: bool = False,
        driver: WorkspaceDriver | None = None,
        ingress_transport: httpx.AsyncBaseTransport | None = None,
        idle_interval_s: float = idle.TICK_INTERVAL_S,
    ) -> None:
        self.settings = settings
        self.migrated = migrated
        self.engine: AsyncEngine | None = None
        self.sessionmaker: async_sessionmaker[AsyncSession] | None = None
        self.crypto: Crypto = Crypto(settings.secret_key_bytes())
        self.workspaces = WorkspaceManager(
            self.db,
            driver or DockerWorkspaceDriver(settings),
            settings,
            self.crypto,
            transport=ingress_transport,
        )
        self.idle_interval_s = idle_interval_s
        self._idle_task: asyncio.Task | None = None
        self._users = 0

    def db(self) -> AbstractAsyncContextManager[AsyncSession]:
        """A session on the gateway database: commits on success, rolls back on error."""
        if self.sessionmaker is None:
            raise RuntimeError("GatewayState is not started")
        return session_scope(self.sessionmaker)

    async def start(self) -> None:
        if self._users == 0:
            if not self.migrated:
                await run_migrations_async(self.settings.database_url)
                self.migrated = True
            self.engine = create_engine(self.settings.database_url)
            self.sessionmaker = create_sessionmaker(self.engine)
            self._idle_task = asyncio.create_task(
                idle.run_idle_loop(self.workspaces, self.idle_interval_s), name=idle.TASK_NAME
            )
        self._users += 1

    async def stop(self) -> None:
        self._users -= 1
        if self._users > 0:
            return
        if self._idle_task is not None:
            self._idle_task.cancel()
            await asyncio.gather(self._idle_task, return_exceptions=True)
            self._idle_task = None
        await self.workspaces.aclose()
        if self.engine is not None:
            await self.engine.dispose()
            self.engine = None
            self.sessionmaker = None

    # Hooks. Routes commit first, then await a hook inside try/except with ``log.exception``,
    # so a failure here never undoes the change or fails the request.

    async def on_llm_default_changed(self, org_id: str) -> None:
        """Re-apply the LLM setup in the org's running workspaces."""
        await self.workspaces.reapply_llm_for_org(org_id)

    async def on_org_deleted(self, workspace_ids: list[str]) -> None:
        """The org and its workspace rows are gone: remove their containers, networks and
        volumes."""
        await self.workspaces.purge(workspace_ids)

    async def on_access_changed(self, org_id: str) -> None:
        """Someone may have lost access in the org: stop their workspaces (rows and volumes
        stay, so restoring access restores the workspace)."""
        await self.workspaces.stop_revoked(org_id)


def _create_app(
    listener: str, settings: EditionSettings | None, state: GatewayState | None
) -> FastAPI:
    gateway = state or GatewayState(settings or get_settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await gateway.start()
        app.state.gateway = gateway
        try:
            if listener == "public":
                async with session_scope(gateway.sessionmaker) as db:
                    await bootstrap(
                        db, gateway.settings, logging.getLogger("edition.bootstrap"), gateway.crypto
                    )
            yield
        finally:
            await gateway.stop()

    app = FastAPI(title=f"edition-gateway ({listener})", lifespan=lifespan)

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True, "listener": listener}

    if listener == "public":
        app.include_router(web_pages.router)
        app.include_router(auth_api.router)
        for module in (me_api, orgs_api, api_keys_api, audit_api):
            app.include_router(module.router)

    return app


def create_public_app(
    settings: EditionSettings | None = None, state: GatewayState | None = None
) -> FastAPI:
    # /llm/* and /internal/* belong to the internal app only; never mount them here.
    return _create_app("public", settings, state)


def create_internal_app(
    settings: EditionSettings | None = None, state: GatewayState | None = None
) -> FastAPI:
    return _create_app("internal", settings, state)
