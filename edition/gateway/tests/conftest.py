import os
import uuid

import httpx
import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from edition_gateway.app import create_internal_app, create_public_app
from edition_gateway.settings import EditionSettings


@pytest.fixture
async def database_url(tmp_path):
    """Isolated database per test: tmp SQLite, or a fresh database on EDITION_TEST_DATABASE_URL."""
    base = os.environ.get("EDITION_TEST_DATABASE_URL")
    if not base:
        yield f"sqlite+aiosqlite:///{tmp_path / 'gateway.db'}"
        return
    name = f"edition_test_{uuid.uuid4().hex}"
    admin = create_async_engine(base, isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    try:
        yield make_url(base).set(database=name).render_as_string(hide_password=False)
    finally:
        async with admin.connect() as conn:
            await conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.dispose()


@pytest.fixture
def settings(database_url) -> EditionSettings:
    return EditionSettings(
        public_url="http://testserver",
        secret_key="BwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyAhIiMkJSY=",
        database_url=database_url,
    )


@pytest.fixture
async def public_app(settings):
    app = create_public_app(settings)
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def internal_app(settings):
    app = create_internal_app(settings)
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def client(public_app):
    transport = httpx.ASGITransport(app=public_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


@pytest.fixture
async def internal_client(internal_app):
    transport = httpx.ASGITransport(app=internal_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://internal") as c:
        yield c


@pytest.fixture
async def db(public_app):
    """A session on the gateway database (committed on success)."""
    from edition_gateway.db.session import session_scope

    async with session_scope(public_app.state.gateway.sessionmaker) as session:
        yield session
