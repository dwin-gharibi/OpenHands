import asyncio

import uvicorn

from .app import GatewayState, create_internal_app, create_public_app
from .db.migrate import run_migrations_async
from .proxy.ws_proxy import MAX_FRAME_BYTES, MAX_QUEUE
from .settings import EditionSettings, get_settings

SERVER_OPTIONS = {
    # uvicorn would otherwise take a 127.0.0.1 peer's X-Forwarded-For and -Proto as the client's
    # address and scheme. The gateway trusts no forwarding headers: the proxy rebuilds them from
    # the connection itself (a trusted-proxy setting comes with Phase 9).
    "proxy_headers": False,
    # Browser sockets: the same message cap and queue as the proxy's upstream sockets.
    "ws_max_size": MAX_FRAME_BYTES,
    "ws_max_queue": MAX_QUEUE,
}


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
            **SERVER_OPTIONS,
        )
    )
    internal = uvicorn.Server(
        uvicorn.Config(
            create_internal_app(settings, state),
            host=settings.listen_host,
            port=settings.internal_port,
            **SERVER_OPTIONS,
        )
    )
    await asyncio.gather(public.serve(), internal.serve())


def main() -> None:
    asyncio.run(serve(get_settings()))


if __name__ == "__main__":
    main()
