from __future__ import annotations

import asyncio
import logging
import signal

import discord

from .bot import JobBot
from .company_registry import CompanyRegistry, RegistryError
from .config import Settings
from .health import start_health_server
from .http import HttpClient
from .service import JobService
from .sources import build_sources
from .store import DatabaseError, open_store

log = logging.getLogger("jobbot")


async def _main(settings: Settings) -> None:
    settings.validate_routing()
    try:
        store = await open_store(settings.database_url, allow_memory=settings.allow_memory_backend)
    except DatabaseError as exc:
        raise SystemExit(f"Startup failed: {exc}") from exc

    http = HttpClient(min_delay=settings.http_min_delay)
    registry = CompanyRegistry(store.backend)
    try:
        await registry.start(settings.target_companies_file)
    except (RegistryError, DatabaseError):
        await store.close()
        raise SystemExit("Startup failed: company registry unavailable; notifications disabled") from None
    await store.configure_regions(settings)
    sources = build_sources(http, settings.enabled_sources, registry, settings=settings)
    if not sources:
        await http.close()
        await store.close()
        raise SystemExit("No job sources are enabled. Check ENABLED_SOURCES.")
    log.info("sources: %s", ", ".join(s.name for s in sources))

    bot = JobBot(settings, store, JobService(sources, registry), http)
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
