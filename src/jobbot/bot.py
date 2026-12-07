from __future__ import annotations

import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import tasks

from .commands import register_commands
from .config import Settings
from .http import HttpClient
from .poller import Poller
from .publisher import DiscordPublisher
from .service import JobService
from .store import Store

log = logging.getLogger(__name__)

STARTUP_DELAY_SECONDS = 30


class JobBot(discord.Client):
    def __init__(
        self, settings: Settings, store: Store, service: JobService, http: HttpClient
    ) -> None:
        super().__init__(intents=discord.Intents.default())
        self.settings = settings
        self.store = store
        self.service = service
        self.web = http
        self.tree = app_commands.CommandTree(self)
        self.poller = Poller(service, store, DiscordPublisher(self, store, service.registry, settings), settings)
        # At most two on-demand searches at once, so /jobs cannot hammer the job sites.
        self.search_slots = asyncio.Semaphore(2)
        self.last_poll_ok = False
        self._closing = False
        self._poll_loop = tasks.loop(minutes=settings.poll_interval_minutes)(self._poll)
        self._poll_loop.before_loop(self._before_poll)
        register_commands(self)
        self.tree.on_error = self._on_command_error  # type: ignore[assignment]

    async def setup_hook(self) -> None:
        # Syncing is rate limited by Discord, so it only happens when asked for (SYNC_COMMANDS=1).
        if self.settings.sync_commands:
            if self.settings.dev_guild_id:
                guild = discord.Object(id=self.settings.dev_guild_id)
                self.tree.copy_global_to(guild=guild)
                synced = await self.tree.sync(guild=guild)
            else:
                synced = await self.tree.sync()
            log.info("synced %d slash commands", len(synced))
        self._poll_loop.start()

    async def on_ready(self) -> None:
        log.info("logged in as %s (%s servers)", self.user, len(self.guilds))

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        data = interaction.data or {}
        if interaction.type is discord.InteractionType.application_command:
            log.info("command /%s received (guild %s)", data.get("name", "?"), interaction.guild_id)

    async def _before_poll(self) -> None:
        await self.wait_until_ready()
        # Give a fresh start a moment to settle; also keeps a crash loop from hammering the sites.
        await asyncio.sleep(STARTUP_DELAY_SECONDS)

    async def _poll(self) -> None:
        try:
            report = await self.poller.run_once()
        except Exception:  # noqa: BLE001 - never let the loop die
            log.exception("hourly run failed")
            self.last_poll_ok = False
            return
        self.last_poll_ok = report.completed and not report.errors
        log.info(
            "run done: %d watches, %d jobs posted, %d baselined, %d source errors, %d db statements "
            "(%d this session)",
            report.watches, report.posted, report.baselined, len(report.errors), report.db_ops,
            self.store.ops,
        )

    async def _on_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        if isinstance(error, app_commands.MissingPermissions):
            message = "You need the **Manage Channels** permission (or Manage Server for `/botstatus`) for that."
        elif isinstance(error, app_commands.CommandOnCooldown):
            message = f"Slow down a little: try again in {int(error.retry_after) + 1}s."
        elif isinstance(error, app_commands.NoPrivateMessage):
            message = "This command only works inside a server."
        else:
            log.exception("command error", exc_info=error)
            message = "Something went wrong. Please try again."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass

    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._poll_loop.is_running():
            task = self._poll_loop.get_task()
            self._poll_loop.cancel()
            if task and task is not asyncio.current_task():
                try:
                    await asyncio.wait_for(task,timeout=30)
                except asyncio.CancelledError:
                    pass
                except asyncio.TimeoutError:
                    log.warning('poll shutdown timed out; durable leases recover on restart')
        await super().close()
        await self.web.close()
        for source in self.service.sources:
            if hasattr(source, 'close'):
                await source.close()
        await self.store.close()
