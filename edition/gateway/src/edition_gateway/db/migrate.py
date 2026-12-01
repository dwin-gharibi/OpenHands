"""Programmatic Alembic (no alembic.ini)."""

import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def _config(database_url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.attributes["database_url"] = database_url
    return cfg


async def run_migrations_async(database_url: str) -> None:
    """Upgrade to head from inside a running event loop.

    Alembic's env.py is invoked in a worker thread, where it runs its own loop
    against the async engine, so this never nests loops.
    """
    await asyncio.to_thread(command.upgrade, _config(database_url), "head")


def run_migrations(database_url: str) -> None:
    """Sync wrapper; only valid when no event loop is running in this thread."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(run_migrations_async(database_url))
        return
    raise RuntimeError(
        "run_migrations() called inside a running loop; await run_migrations_async()"
    )
