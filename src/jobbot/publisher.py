from __future__ import annotations

import logging
import asyncio
import aiohttp

import discord

from .formatting import EMBEDS_PER_MESSAGE, chunk_embeds, job_embed
from .company_registry import CompanyRegistry
from .personal_policy import evaluate_job
from .models import MatchClassification
from .models import Job, Watch
from .store import Store
from .delivery import DeliveryResult
from .routing import route_jobs
from .discord_safety import safe_text

log = logging.getLogger(__name__)


class DiscordPublisher:
    """Sends hourly results to the channel a watch belongs to."""

    def __init__(self, client: discord.Client, store: Store, registry: CompanyRegistry, settings=None) -> None:
        self.settings = settings
        self.registry = registry
        self.client = client
        self.store = store

    async def _channel(self, channel_id: int) -> discord.abc.Messageable | None:
        channel = self.client.get_channel(channel_id)
        if channel is None:
            channel = await self.client.fetch_channel(channel_id)
        return channel  # type: ignore[return-value]

    async def post_jobs(self, watch: Watch, jobs: list[Job], more: int) -> bool:
        try:
            channel = await self._channel(watch.channel_id)
        except discord.NotFound:
            log.warning("channel %s is gone; pausing watch %s", watch.channel_id, watch.id)
            await self.store.set_enabled(watch.id, False)
            return True
        except discord.Forbidden:
            log.warning("no access to channel %s for watch %s", watch.channel_id, watch.id)
            return False
        except discord.HTTPException as exc:
            log.warning("could not load channel %s: %s", watch.channel_id, exc)
            return False
        if channel is None:
            return False
        if self.settings and self.settings.discord_guild_id and getattr(getattr(channel,'guild',None),'id',None) != self.settings.discord_guild_id:
            return False

        jobs = self.registry.filter_jobs([j for j in jobs if j.match_classification != MatchClassification.REJECTED])
        if not jobs:
            return True

        ping = f"<@&{watch.notify_role_id}> " if watch.notify_role_id else ""
        noun = "job" if len(jobs) + more == 1 else "jobs"
        header = f"{ping}**{len(jobs) + more} new {noun}** for `{watch.query.describe()}` (watch #{watch.id})"
        if more:
            header += f"\nShowing the newest {len(jobs)}. Use `/jobs` to search for more."
        mentions = discord.AllowedMentions(
            everyone=False,
            users=False,
            roles=[discord.Object(id=watch.notify_role_id)] if watch.notify_role_id else False,
        )
        try:
            first_message = True
            for start in range(0, len(jobs), EMBEDS_PER_MESSAGE):
                async with self.registry.output(jobs[start:start + EMBEDS_PER_MESSAGE]) as current:
                    current = [evaluate_job(j, watch.query) for j in current]
                    current = route_jobs([j for j in current if j.match_classification != MatchClassification.REJECTED],watch,self.settings)
                    if current:
                        for embeds in chunk_embeds([job_embed(j) for j in current]):
                            await channel.send(
                                content=(ping + safe_text(header.removeprefix(ping),1800)) if first_message else None,
                                embeds=embeds,
                                allowed_mentions=mentions,
                            )
                            first_message = False
        except discord.Forbidden:
            log.warning("missing permission to post in channel %s", watch.channel_id)
            return False
        except discord.HTTPException as exc:
            log.warning("posting to channel %s failed: %s", watch.channel_id, exc)
            return False
        return True

    async def deliver_group(self,watch,jobs):
        """One Discord message only. The outbox marks/acks each group independently."""
        try:
            if hasattr(self.store.backend,'_pool'):
                try:
                    await self.registry.reload()
                    await self.store.refresh_watches()
                except Exception:
                    return DeliveryResult('RETRYABLE',error='registry unavailable')
            if not self.registry.ready:return DeliveryResult('RETRYABLE',error='registry unavailable')
            channel=await self._channel(watch.channel_id)
            if not self.registry.ready:return DeliveryResult('RETRYABLE',error='registry unavailable')
            current_watch=self.store.get_watch(watch.id)
            if current_watch is None or not current_watch.enabled or current_watch.channel_id!=watch.channel_id:
                return DeliveryResult('SUPPRESSED',error='watch disabled/removed/reconfigured')
            watch=current_watch
            if channel is None:return DeliveryResult('PERMANENT_FAILURE',error='channel unavailable')
            if self.settings and self.settings.discord_guild_id and getattr(getattr(channel,'guild',None),'id',None)!=self.settings.discord_guild_id:
                return DeliveryResult('PERMANENT_FAILURE',error='channel guild mismatch')
            async with self.registry.output(jobs) as current:
                current=[evaluate_job(j,watch.query) for j in current if not j.delivery_evidence_uncertain]
                current=route_jobs([j for j in current if j.match_classification!=MatchClassification.REJECTED],watch,self.settings)
                sent_ids=tuple(j.canonical_job_id for j in current)
                suppressed=tuple(j.canonical_job_id for j in jobs if j.canonical_job_id not in sent_ids)
                if not current:return DeliveryResult('SUPPRESSED',suppressed_ids=suppressed,error='eligibility changed')
                embeds=[job_embed(j) for j in current]
                if len(embeds)>10 or sum(len(e) for e in embeds)>6000:
                    return DeliveryResult('PERMANENT_FAILURE',error='invalid message group size')
                ping=f'<@&{watch.notify_role_id}> ' if watch.notify_role_id else ''
                mentions=discord.AllowedMentions(everyone=False,users=False,
                    roles=[discord.Object(id=watch.notify_role_id)] if watch.notify_role_id else False)
                message=await channel.send(content=ping+'Eligible vacancy discovery — posting date may be unknown; see each card.',
                                           embeds=embeds,allowed_mentions=mentions)
                return DeliveryResult('DELIVERED',str(message.id) if getattr(message,'id',None) is not None else None,
                                      sent_ids=sent_ids,suppressed_ids=suppressed)
        except (discord.Forbidden,discord.NotFound):
            return DeliveryResult('PERMANENT_FAILURE',error='Discord channel missing or permission denied')
        except discord.HTTPException as exc:
            if exc.status==429:return DeliveryResult('RETRYABLE',error='Discord rate limited',retry_after=getattr(exc,'retry_after',60))
            if exc.status>=500:return DeliveryResult('DELIVERY_UNKNOWN',error='ambiguous Discord server response')
            return DeliveryResult('PERMANENT_FAILURE',error='Discord rejected request')
        except aiohttp.ClientConnectorError:
            return DeliveryResult('RETRYABLE',error='connection could not be established')
        except (asyncio.TimeoutError,ConnectionError,aiohttp.ClientError):
            return DeliveryResult('DELIVERY_UNKNOWN',error='ambiguous transport acknowledgment')

    async def post_notice(self, channel_id: int, text: str) -> None:
        try:
            channel = await self._channel(channel_id)
            if channel is not None and (not self.settings or not self.settings.discord_guild_id or getattr(getattr(channel,'guild',None),'id',None) == self.settings.discord_guild_id):
                await channel.send(safe_text(text,1900), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            log.warning("could not send notice to channel %s: %s", channel_id, exc)
