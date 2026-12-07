"""Slash commands: /watch (configure a channel), /jobs (search now), /botstatus."""

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Literal, Optional

import discord
from discord import app_commands

from .filters import build_query
from .formatting import EMBEDS_PER_MESSAGE, chunk_embeds, job_embed
from .models import Job
from .company_commands import CompaniesGroup, find_company, Priority
from .discord_safety import respond, safe_text
from .status import status_text
from .service import sort_jobs
from .store import DatabaseError
from .util import format_age, parse_since, utcnow

if TYPE_CHECKING:
    from .bot import JobBot

log = logging.getLogger(__name__)

MAX_WATCHES_PER_CHANNEL = 10
MAX_WATCHES_PER_GUILD = 50
MAX_RESULTS_SHOWN = 10 * EMBEDS_PER_MESSAGE  # 100 jobs, sent as 10 messages
MIN_SINCE = timedelta(minutes=10)
MAX_SINCE = timedelta(days=7)

# The dropdown for the work type. "any" means onsite, hybrid or remote.
Workplace = Literal["any", "onsite", "hybrid", "remote", "onsite+hybrid", "hybrid+remote", "onsite+remote"]
RegionFilter = Literal['India','London/Dublin','Remote India','All']
MatchFilter = Literal['HIGH_MATCH','GOOD_MATCH','STRETCH_MATCH','NEEDS_REVIEW']
REGION_VALUES = {'India':'INDIA','London/Dublin':'LONDON_DUBLIN','Remote India':'REMOTE_INDIA'}

WORKPLACE_HELP = "Work type: any (default), onsite, hybrid, remote, or a mix like onsite+hybrid"

WATCH_PERMISSION_TEXT = "You need the **Manage Channels** permission to change a channel's job alerts."


async def _db_guard(interaction: discord.Interaction, exc: Exception) -> None:
    log.error("database error in command: %s", exc)
    message = "The database is not reachable right now. Please try again in a few minutes."
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)


class WatchGroup(app_commands.Group):
    def __init__(self, bot: "JobBot") -> None:
        super().__init__(
            name="watch",
            description="Set up hourly job alerts for this channel",
            guild_only=True,
            default_permissions=discord.Permissions(manage_channels=True),
        )
        self.bot = bot

    async def interaction_check(self, interaction):
        if self.bot.settings.discord_guild_id and interaction.guild_id != self.bot.settings.discord_guild_id:
            await respond(interaction, 'This personal tracker is restricted to the configured guild.')
            return False
        return True

    @app_commands.command(name="add", description="Post new matching jobs in this channel every hour")
    @app_commands.describe(
        role="Job title(s), e.g. 'software engineer' or 'backend engineer, sde' (comma separated)",
        yoe_min="Minimum years of experience",
        yoe_max="Maximum years of experience",
        location="Where, e.g. 'India', 'Bangalore, Hyderabad' or 'India or remote'",
        workplace=WORKPLACE_HELP,
        notify_role="Optional Discord role to ping when new jobs are posted",
    )
    @app_commands.checks.has_permissions(manage_channels=True)
    async def add(
        self,
        interaction: discord.Interaction,
        role: app_commands.Range[str, 2, 200],
        yoe_min: app_commands.Range[int, 0, 40] = 0,
        yoe_max: app_commands.Range[int, 0, 50] = 50,
        location: app_commands.Range[str, 2, 100] = "India",
        workplace: Workplace = "any",
        notify_role: Optional[discord.Role] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=False)
        store = self.bot.store
        if yoe_min > yoe_max:
            await interaction.followup.send(
                f"`yoe_min` ({yoe_min}) cannot be greater than `yoe_max` ({yoe_max}).", ephemeral=True
            )
            return
        query = build_query(role, yoe_min, yoe_max, location, workplace)
        if not query.roles:
            await interaction.followup.send("Please give at least one job title.", ephemeral=True)
            return
        if store.watch_count(channel_id=interaction.channel_id) >= MAX_WATCHES_PER_CHANNEL:
            await interaction.followup.send(
                f"This channel already has {MAX_WATCHES_PER_CHANNEL} watches. Remove one with `/watch remove`.",
                ephemeral=True,
            )
            return
        if store.watch_count(guild_id=interaction.guild_id) >= MAX_WATCHES_PER_GUILD:
            await interaction.followup.send(
                f"This server already has {MAX_WATCHES_PER_GUILD} watches.", ephemeral=True
            )
            return

        channel = interaction.channel
        me = interaction.guild.me if interaction.guild else None
        warnings: list[str] = []
        if channel is not None and me is not None:
            perms = channel.permissions_for(me)
            if not (perms.send_messages and perms.embed_links):
                await interaction.followup.send(
                    "I need the **Send Messages** and **Embed Links** permissions in this channel "
                    "before I can post jobs here.",
                    ephemeral=True,
                )
                return
            if notify_role and not (notify_role.mentionable or perms.mention_everyone):
                warnings.append(
                    f"{notify_role.mention} is not mentionable and I do not have **Mention Everyone**, "
                    "so it will not be pinged. Make the role mentionable to fix this."
                )
        try:
            watch = await store.add_watch(
                guild_id=interaction.guild_id,
                channel_id=interaction.channel_id,
                role=role.strip(),
                yoe_min=yoe_min,
                yoe_max=yoe_max,
                location=location.strip(),
                workplace=workplace,
                notify_role_id=notify_role.id if notify_role else None,
                created_by=interaction.user.id,
            )
        except DatabaseError as exc:
            await _db_guard(interaction, exc)
            return
        text = (
            f"Watch **#{watch.id}** saved: `{watch.query.describe()}`.\n"
            "New jobs from the last hour are posted here every hour. "
            "Use `/jobs` to look back further."
        )
        if warnings:
            text += "\n" + "\n".join(warnings)
        await interaction.followup.send(text, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="list", description="Show the job alerts set up in this channel")
    async def list_watches(self, interaction: discord.Interaction) -> None:
        watches = self.bot.store.watches_for_channel(interaction.channel_id)
        if not watches:
            await interaction.response.send_message(
                "No job alerts here yet. Add one with `/watch add`.", ephemeral=True
            )
            return
        lines = []
        for w in watches:
            state = ("active" if w.enabled else "paused") + (f" · managed {w.managed_region}" if w.managed_region else "")
            ping = f" · pings <@&{w.notify_role_id}>" if w.notify_role_id else ""
            lines.append(f"**#{w.id}** `{w.query.describe()}` · {state}{ping}")
        await interaction.response.send_message(
            "\n".join(lines), ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    async def _change(
        self, interaction: discord.Interaction, watch_id: int, action: str
    ) -> None:
        store = self.bot.store
        watch = store.get_watch(watch_id)
        if watch is None or watch.guild_id != interaction.guild_id:
            await interaction.response.send_message(f"No watch #{watch_id} in this server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            if action == "remove" and watch.managed_region:
                await interaction.followup.send('Managed watches cannot be deleted here; use /watch pause. Configuration controls their destinations.',ephemeral=True)
                return
            if action == "remove":
                await store.remove_watch(watch_id)
                text = f"Watch #{watch_id} removed."
            elif action == "pause":
                await store.set_enabled(watch_id, False)
                text = f"Watch #{watch_id} paused."
            else:
                await store.set_enabled(watch_id, True)
                text = f"Watch #{watch_id} resumed."
        except DatabaseError as exc:
            await _db_guard(interaction, exc)
            return
        await interaction.followup.send(text, ephemeral=True)

    @app_commands.command(name="remove", description="Delete a job alert")
    @app_commands.describe(watch_id="The number shown by /watch list")
    @app_commands.checks.has_permissions(manage_channels=True)
    async def remove(self, interaction: discord.Interaction, watch_id: int) -> None:
        await self._change(interaction, watch_id, "remove")

    @app_commands.command(name="pause", description="Stop posting for a job alert without deleting it")
    @app_commands.describe(watch_id="The number shown by /watch list")
    @app_commands.checks.has_permissions(manage_channels=True)
    async def pause(self, interaction: discord.Interaction, watch_id: int) -> None:
        await self._change(interaction, watch_id, "pause")

    @app_commands.command(name="resume", description="Start posting again for a paused job alert")
    @app_commands.describe(watch_id="The number shown by /watch list")
    @app_commands.checks.has_permissions(manage_channels=True)
    async def resume(self, interaction: discord.Interaction, watch_id: int) -> None:
        await self._change(interaction, watch_id, "resume")


def _since_label(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def register_commands(bot: "JobBot") -> None:
    tree = bot.tree
    tree.add_command(WatchGroup(bot))
    tree.add_command(CompaniesGroup(bot))

    @tree.command(name="jobs", description="Search for jobs now, e.g. what you missed while away")
    @app_commands.guild_only()
    @app_commands.describe(
        since="How far back to look: 1h, 6h, 24h, 3d, 7d (default 24h)",
        role="Job title(s). Leave empty to use this channel's watches",
        yoe_min="Minimum years of experience",
        yoe_max="Maximum years of experience",
        location="e.g. 'India', 'Bangalore' or 'India or remote'",
        workplace=WORKPLACE_HELP,
        private="Only show the results to you",
        include_undated="Also list Instahyre's current matches (it shows no posting date, so they may be older)",
    )
    @app_commands.checks.cooldown(1, 30.0, key=lambda i: (i.guild_id, i.user.id))
    async def jobs(
        interaction: discord.Interaction,
        since: str = "24h",
        role: Optional[app_commands.Range[str, 2, 200]] = None,
        yoe_min: app_commands.Range[int, 0, 40] = 0,
        yoe_max: app_commands.Range[int, 0, 50] = 50,
        location: Optional[app_commands.Range[str, 2, 100]] = None,
        workplace: Workplace = "any",
        private: bool = False,
        include_undated: bool = False,
        region: Optional[RegionFilter] = None,
        company: Optional[str] = None,
        classification: Optional[MatchFilter] = None,
        priority: Optional[Priority] = None,
    ) -> None:
        if bot.settings.discord_guild_id and getattr(interaction,'guild_id',None) != bot.settings.discord_guild_id:
            await respond(interaction,'This personal tracker is restricted to the configured guild.'); return
        selected = find_company(bot.service.registry,company) if company else None
        if company and selected is None:
            await respond(interaction,'Company not approved. /jobs cannot approve arbitrary employers.'); return
        if selected and not selected.enabled:
            await respond(interaction,'Company is paused; an authorized administrator must resume it.'); return

        def narrow(jobs):
            return [j for j in jobs if (selected is None or j.company_id==selected.company_id)
                    and (region not in REGION_VALUES or REGION_VALUES[region] in j.target_regions)
                    and (classification is None or j.match_classification==classification)
                    and (priority is None or j.company_priority_category==priority)]

        delta = parse_since(since)
        if delta is None or delta < MIN_SINCE or delta > MAX_SINCE:
            await interaction.response.send_message(
                "`since` must look like `30m`, `1h`, `6h`, `24h` or `3d`, between 10 minutes and 7 days.",
                ephemeral=True,
            )
            return
        if yoe_min > yoe_max:
            await interaction.response.send_message(
                "`yoe_min` cannot be greater than `yoe_max`.", ephemeral=True
            )
            return

        if role or any(value is not None for value in (region,company,classification,priority)):
            default_location = 'London, Dublin' if region=='London/Dublin' else 'India, London, Dublin or remote' if region=='All' or region is None and company else 'India'
            default_workplace = 'remote' if region=='Remote India' else 'onsite+hybrid' if region=='India' else workplace
            queries = [build_query(role or 'software engineer', yoe_min, yoe_max, location or default_location,
                                   default_workplace if workplace=='any' else workplace)]
        else:
            watches = bot.store.watches_for_channel(interaction.channel_id)
            queries = [w.query for w in watches if w.enabled] or [w.query for w in watches]
            if not queries:
                await interaction.response.send_message(
                    "This channel has no watches. Pass a `role` or `region`, or set one up with `/watch add`.",
                    ephemeral=True,
                )
                return
        await interaction.response.defer(ephemeral=private, thinking=True)

        label = _since_label(delta)
        found: dict[str, Job] = {}
        errors: dict[str, str] = {}
        async with bot.search_slots:
            for query in queries:
                jobs_found, source_errors = await bot.service.search(
                    query, delta, include_undated=include_undated
                )
                for job in jobs_found:
                    found.setdefault(job.uid, job)
                for name, err in source_errors.items():
                    errors[name] = str(err)
        results = narrow(bot.service.final_jobs(list(found.values())))
        now = utcnow()

        searched = " | ".join(q.describe() for q in queries)
        notes: list[str] = [f"Searched: `{searched[:300]}`"]
        if include_undated:
            if any(j.posted_at is None for j in results):
                notes.append(
                    "Instahyre does not show posting dates, so its results are the best current matches, "
                    "not necessarily posted within that window."
                )
        else:
            notes.append("Instahyre is left out (no posting dates). Add `include_undated:True` to include it.")
        if errors:
            notes.append("Partial/unavailable sources: " + ", ".join(sorted(errors)) + ". Failed sources do not establish that no jobs exist.")

        if selected and not any(b.enabled and b.verification_status=='verified' for b in selected.boards):
            notes.append('Official coverage is unverified for this company; general-source discovery is not guaranteed.')
        if not results:
            message = 'Search unavailable or incomplete; no matching listings returned by available sources.' if errors else 'No matching listings found in the returned results.'
            await interaction.followup.send(
                safe_text(message + f" Last {label}.\n" + "\n".join(notes),1900),
                ephemeral=private,
            )
            return

        shown = results[:MAX_RESULTS_SHOWN]
        hidden = len(results) - len(shown)
        header = f"**{len(results)} job{'s' if len(results) != 1 else ''}** in the last {label}"
        newest = next((j.posted_at for j in shown if j.posted_at), None)
        if newest:
            header += f" (newest {format_age(newest, now)})"
        if hidden:
            header += f"\nShowing the newest {len(shown)}. Narrow the search to see the rest."
        if notes:
            header += "\n" + "\n".join(notes)

        first_message = True
        for start in range(0, len(shown), EMBEDS_PER_MESSAGE):
            async with bot.service.registry.output(shown[start:start + EMBEDS_PER_MESSAGE]) as current:
                current = narrow(bot.service.final_jobs(current))
                if current:
                    for embeds in chunk_embeds([job_embed(j) for j in current]):
                        await interaction.followup.send(
                            content=safe_text(header,1900) if first_message else None,
                            embeds=embeds,
                            ephemeral=private,
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                        first_message = False

    @tree.command(name="botstatus", description="Show source health and database usage")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def botstatus(interaction: discord.Interaction) -> None:
        if bot.settings.discord_guild_id and getattr(interaction,'guild_id',None) != bot.settings.discord_guild_id:
            await respond(interaction,'This personal tracker is restricted to the configured guild.');return
        await respond(interaction,status_text(bot))

    @jobs.autocomplete('company')
    async def approved_company_autocomplete(interaction:discord.Interaction,current:str):
        if bot.settings.discord_guild_id and interaction.guild_id != bot.settings.discord_guild_id:
            return []
        names = [c for c in sorted(bot.service.registry.list_companies(),key=lambda c:c.normalized_name)
                 if current.casefold() in c.display_name.casefold()]
        return [app_commands.Choice(name=(c.display_name + (' (paused)' if not c.enabled else ''))[:100],value=c.company_id) for c in names[:25]]
