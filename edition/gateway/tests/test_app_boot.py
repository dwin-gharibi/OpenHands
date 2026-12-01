import asyncio

import pytest
from pydantic import ValidationError
from sqlalchemy import text

from edition_gateway import __main__ as entry
from edition_gateway.app import create_internal_app, create_public_app
from edition_gateway.db.migrate import run_migrations, run_migrations_async
from edition_gateway.settings import EditionSettings


async def test_public_and_internal_healthz(client, internal_client):
    r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "listener": "public"}
    r = await internal_client.get("/healthz")
    assert r.json() == {"ok": True, "listener": "internal"}


def test_missing_required_settings_raises(monkeypatch):
    for name in ("PUBLIC_URL", "SECRET_KEY", "DATABASE_URL"):
        monkeypatch.delenv(f"EDITION_{name}", raising=False)
    with pytest.raises(ValidationError) as exc:
        EditionSettings(_env_file=None)
    missing = {e["loc"][0] for e in exc.value.errors()}
    assert missing == {"public_url", "secret_key", "database_url"}


def test_settings_defaults_and_allowed_origins(settings):
    assert settings.allowed_origins == ["http://testserver"]
    assert settings.public_port == 8080 and settings.internal_port == 8081


async def _versions(settings):
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(settings.database_url)
    try:
        async with engine.connect() as conn:
            return (await conn.execute(text("select version_num from alembic_version"))).all()
    finally:
        await engine.dispose()


async def test_migrations_run_idempotently(settings):
    await run_migrations_async(settings.database_url)
    await run_migrations_async(settings.database_url)
    assert [tuple(r) for r in await _versions(settings)] == [("0001",)]


def test_sync_run_migrations_without_loop(settings):
    run_migrations(settings.database_url)
    assert [tuple(r) for r in asyncio.run(_versions(settings))] == [("0001",)]


async def test_internal_paths_not_on_public_app(client):
    assert (await client.get("/llm/v1/model/info")).status_code == 404
    assert (await client.get("/internal/x")).status_code == 404


async def test_apps_share_state_hook(public_app):
    gw = public_app.state.gateway
    assert gw.crypto is None
    assert await gw.on_llm_default_changed("org") is None


async def test_main_runs_migrations_once_and_serves_both(settings, monkeypatch):
    calls = []
    served = []

    async def fake_migrate(url):
        calls.append(url)

    class FakeServer:
        def __init__(self, config):
            self.config = config

        async def serve(self):
            app = self.config.app
            # lifespan must not migrate again
            async with app.router.lifespan_context(app):
                served.append((self.config.host, self.config.port, app.state.gateway))

    monkeypatch.setattr(entry, "run_migrations_async", fake_migrate)
    monkeypatch.setattr(entry.uvicorn, "Server", FakeServer)
    await entry.serve(settings)
    assert calls == [settings.database_url]
    assert {(h, p) for h, p, _ in served} == {
        (settings.listen_host, settings.public_port),
        (settings.listen_host, settings.internal_port),
    }
    # one shared state instance across both listeners
    assert served[0][2] is served[1][2]


async def test_lifespan_migrates_when_started_standalone(settings):
    app = create_public_app(settings)
    async with app.router.lifespan_context(app):
        assert [tuple(r) for r in await _versions(settings)] == [("0001",)]
    app2 = create_internal_app(settings)
    async with app2.router.lifespan_context(app2):
        pass
