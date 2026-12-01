import asyncio

import uvicorn

from .app import GatewayState, create_internal_app, create_public_app
from .db.migrate import run_migrations_async
from .settings import EditionSettings, get_settings


async def serve(settings: EditionSettings) -> None:
    # Migrate once here, before either listener starts; the shared state is marked
    # migrated so neither lifespan repeats it.
    await run_migrations_async(settings.database_url)
    state = GatewayState(settings, migrated=True)
    public = uvicorn.Server(
        uvicorn.Config(
            create_public_app(settings, state),
            host=settings.listen_host,
            port=settings.public_port,
        )
    )
    internal = uvicorn.Server(
        uvicorn.Config(
            create_internal_app(settings, state),
            host=settings.listen_host,
            port=settings.internal_port,
        )
    )
    await asyncio.gather(public.serve(), internal.serve())


def main() -> None:
    asyncio.run(serve(get_settings()))


if __name__ == "__main__":
    main()
