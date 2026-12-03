from __future__ import annotations

import time
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from .bot import JobBot

STARTUP_GRACE_SECONDS = 300


async def start_health_server(bot: "JobBot", port: int) -> web.AppRunner | None:
    """GET /health for container platforms. It never queries the database."""
    if port <= 0:
        return None
    started = time.monotonic()

    async def health(_: web.Request) -> web.Response:
        ready = bot.is_ready()
        healthy = ready or (time.monotonic() - started) < STARTUP_GRACE_SECONDS
        body = {
            "status": "ok" if healthy else "unhealthy",
            "discord_ready": ready,
            "uptime_seconds": int(time.monotonic() - started),
            "db_statements_this_session": bot.store.ops,
        }
        return web.json_response(body, status=200 if healthy else 503)

    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/", health)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    return runner
