import httpx
import pytest

from edition_gateway.app import create_internal_app, create_public_app
from edition_gateway.settings import EditionSettings


@pytest.fixture
def settings(tmp_path) -> EditionSettings:
    return EditionSettings(
        public_url="http://testserver",
        secret_key="test-secret-key-0123456789abcdef0123456789abcdef",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'gateway.db'}",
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
