from __future__ import annotations

import asyncio
import logging
import signal

import discord

from .bot import JobBot
from .config import Settings
from .health import start_health_server
from .http import HttpClient
from .service import JobService
from .sources import build_sources
from .sources.company_boards import load_companies
from .store import DatabaseError, open_store

log = logging.getLogger("jobbot")


async def _main(settings: Settings) -> None:
    try:
        store = await open_store(settings.database_url)
    except DatabaseError as exc:
        raise SystemExit(f"Startup failed: {exc}") from exc

    http = HttpClient(min_delay=settings.http_min_delay)
    companies = load_companies(settings.companies_file)
    sources = build_sources(http, settings.enabled_sources, companies)
    if not sources:
        raise SystemExit("No job sources are enabled. Check ENABLED_SOURCES.")
    log.info("sources: %s", ", ".join(s.name for s in sources))

    bot = JobBot(settings, store, JobService(sources), http)
    runner = await start_health_server(bot, settings.port)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, lambda: asyncio.create_task(bot.close()))
        except NotImplementedError:  # Windows: Ctrl+C is handled by asyncio.run
            pass
    try:
        async with bot:
            await bot.start(settings.discord_token)
    except discord.LoginFailure:
        raise SystemExit("Discord rejected DISCORD_TOKEN. Reset the token in the Developer Portal.") from None
    finally:
        if runner is not None:
            await runner.cleanup()


def run() -> None:
    settings = Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    try:
        asyncio.run(_main(settings))
    except KeyboardInterrupt:
        pass
