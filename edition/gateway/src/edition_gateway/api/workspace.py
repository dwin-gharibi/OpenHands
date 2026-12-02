"""The caller's own workspace in their current org: its state, starting it, restarting it."""

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Workspace
from ..proxy.http_proxy import is_running
from ..proxy.rules import NO_ACTIVE_ORG, WORKSPACE_NOT_ANSWERING
from ..rbac.identity import RequestIdentity
from .common import PREFIX, Db, identity_in_org

router = APIRouter(prefix=PREFIX)


async def _in_org(request: Request, db: AsyncSession) -> RequestIdentity:
    identity = await identity_in_org(request, db)
    if identity.org is None:
        raise HTTPException(403, NO_ACTIVE_ORG)
    # Resolving touched the session: commit before the workspace manager uses the database.
    await db.commit()
    return identity


@router.get("/workspace/status")
async def workspace_status(request: Request, db: Db) -> dict:
    """``{status, error}``. Reading it never starts the workspace, nor creates its record: a
    workspace that does not exist yet is ``stopped``. A running workspace that did not answer
    the proxy is ``running`` with an error."""
    identity = await _in_org(request, db)
    assert identity.org is not None
    found = await db.execute(
        select(Workspace.id).where(
            Workspace.user_id == identity.user.id, Workspace.org_id == identity.org.id
        )
    )
    ws_id = found.scalar_one_or_none()
    gateway = request.app.state.gateway
    state = await gateway.workspaces.status(ws_id) if ws_id else None
    if state is None:
        return {"status": "stopped", "error": None}
    if gateway.proxy.not_answering(ws_id, state):
        return {"status": state.status, "error": WORKSPACE_NOT_ANSWERING}
    return {"status": state.status, "error": state.error}


@router.post("/workspace/start", status_code=202)
async def workspace_start(request: Request, db: Db) -> dict:
    """Starts the workspace in the background, also right after a failed start (the starting
    page's "Try again"); poll the status for the outcome."""
    identity = await _in_org(request, db)
    _, state = await request.app.state.gateway.proxy.own_workspace(identity, retry=True)
    return {"status": "running" if is_running(state) else "starting"}


@router.post("/workspace/restart", status_code=202)
async def workspace_restart(request: Request, db: Db) -> dict:
    """Stops the workspace and starts it again, in the background, keeping its keys and
    volumes: for a running workspace that does not answer (the starting page's "Try again")."""
    identity = await _in_org(request, db)
    gateway = request.app.state.gateway
    ws, _ = await gateway.proxy.own_workspace(identity, start=False)
    gateway.proxy.trigger_restart(ws.id)
    return {"status": "starting"}
