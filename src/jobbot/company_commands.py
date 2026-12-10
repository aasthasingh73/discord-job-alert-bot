"""Guild-scoped runtime company administration using the single registry service."""
import asyncio
from dataclasses import asdict, fields, replace
import io
import json
import time
from typing import Literal, Optional

import discord
from discord import app_commands

from .company_registry import Company, RegistryError, RegistryConflict, new_company, validate_records
from .discord_safety import authorize, respond, safe_url
from .store import DatabaseError

Priority = Literal['Tier 1','Tier 2','Watch','Opportunistic','Secondary']
MAX_IMPORT_BYTES = 256 * 1024
MAX_IMPORT_RECORDS = 500
CONFIRM_SECONDS = 120
MAX_CONFIRMATIONS = 32


def find_company(registry, value):
    return next((c for c in registry.list_companies() if c.company_id == value), None) or registry.lookup(value, enabled_only=False)


def coverage_summary(registry):
    companies = registry.list_companies()
    statuses = registry.coverage()
    return dict(total=len(companies),active=sum(c.enabled for c in companies),paused=sum(not c.enabled for c in companies),
        verified=sum(c['status'] in {'Verified official integration','VERIFIED_OFFICIAL','VERIFIED_OFFICIAL_EMPTY'} for c in statuses),
        general_source_only=sum(c['status'] in {'General-source discovery only','GENERAL_SOURCE_ONLY'} for c in statuses),
        pending=sum(c['status'] in {'Pending verification','PENDING_RESEARCH','IMPLEMENTED_UNVERIFIED'} for c in statuses),
        custom_required=sum(c['status'] in {'Custom integration required','CUSTOM_INTEGRATION_REQUIRED','ACCESS_RESTRICTED'} for c in statuses))


def company_health(bot,company_id=None):
    rows=[h for h in bot.poller.history.state['health'].values() if h.get('board') and (company_id is None or h.get('company_id')==company_id)]
    if not rows:return 'Not polled this session; verification and operational health are separate.'
    counts=__import__('collections').Counter(h.get('health_kind') or h['status'] for h in rows)
    return '; '.join(f'{kind}: {count}' for kind,count in sorted(counts.items()))



def parse_import(payload, registry):
    if len(payload) > MAX_IMPORT_BYTES:
        raise RegistryError('Attachment exceeds 256 KiB')
    def unique_object(pairs):
        result = {}
        for key,value in pairs:
            if key in result:
                raise RegistryError('Duplicate JSON object key')
            result[key]=value
        return result
    try:
        data=json.loads(payload.decode('utf-8'), object_pairs_hook=unique_object,
                        parse_constant=lambda value: (_ for _ in ()).throw(RegistryError('Invalid JSON number')))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise RegistryError('Malformed sanitized JSON import') from exc
    if not isinstance(data,list) or not 0 <= len(data) <= MAX_IMPORT_RECORDS:
        raise RegistryError('Import must contain 0–500 company records')
    result=[]
    for raw in data:
        if not isinstance(raw,dict):
            raise RegistryError('Every entry must be a company object')
        if 'name' in raw:
            if set(raw) - {'name','priority','enabled','careers_url'} or not {'name','priority'} <= set(raw):
                raise RegistryError('Only sanitized company fields are accepted')
            company=new_company(raw['name'],raw['priority'])
            old=find_company(registry, company.company_id)
            if old:
                company=replace(old,current_priority=raw['priority'],priority_category=company.priority_category)
            url=raw.get('careers_url','')
            company=replace(company,enabled=raw.get('enabled',old.enabled if old else True),pending_careers_url=url or (old.pending_careers_url if old else ''))
        else:
            # Full sanitized export format: unknown top-level and nested fields are rejected.
            if set(raw)-{field.name for field in fields(Company)}:
                raise RegistryError('Unexpected private or unsupported fields')
            company=validate_records([raw])[0]
            old=find_company(registry,company.company_id)
            if old and company.original_priority != old.original_priority:
                raise RegistryError('Imported original priority cannot overwrite existing history')
            known_aliases=set(old.aliases) if old else set()
            if any(alias not in known_aliases for alias in company.aliases):
                raise RegistryError('New aliases require independent verification before import')
            known_boards=set(old.boards) if old else set()
            company=replace(company,boards=tuple(b if b in known_boards else replace(b,enabled=False,
                verification_status='pending',verified_at=None) for b in company.boards),
                careers_url=old.careers_url if old else '',
                pending_careers_url=company.pending_careers_url or (company.careers_url if not old or company.careers_url!=old.careers_url else ''),
                verification_status=old.verification_status if old else 'pending',
                verification_evidence=old.verification_evidence if old else '', verified_at=old.verified_at if old else None,
                coverage_status=old.coverage_status if old else 'pending', coverage_evidence=old.coverage_evidence if old else '')
        if company.priority_category not in {'Tier 1','Tier 2','Watch','Opportunistic','Secondary'}:
            raise RegistryError('Unknown priority category')
        if len(company.display_name)>100 or len(company.effective_priority)>160 or len(company.original_priority)>160:
            raise RegistryError('Company name or priority is too long')
        result.append(company)
    imported=validate_records(result,allow_empty=True)
    # Validate merge against every existing name, alias and board before presenting dry-run.
    updates={c.company_id:c for c in imported}
    merged=tuple(updates.pop(c.company_id,c) for c in registry.list_companies())+tuple(updates.values())
    validate_records(merged)
    return tuple(asdict(c) for c in imported)


class RegistryConfirmation(discord.ui.View):
    def __init__(self, group, interaction, operation, apply):
        super().__init__(timeout=CONFIRM_SECONDS)
        self.group,self.operation,self.apply=group,operation,apply
        self.user_id,self.guild_id,self.channel_id=interaction.user.id,interaction.guild_id,interaction.channel_id
        self.expires_at=time.monotonic()+CONFIRM_SECONDS
        self.used=False
        self.lock=asyncio.Lock()

    async def _check(self, interaction):
        if (interaction.user.id,interaction.guild_id,interaction.channel_id)!=(self.user_id,self.guild_id,self.channel_id):
            await respond(interaction,'This confirmation belongs to another user/guild/channel.')
            return False
        return await authorize(interaction,self.group.bot.settings,admin=True)

    def _close(self):
        self.used=True
        self.stop()
        self.group.pending.discard(self)

    async def on_timeout(self):
        self._close()

    @discord.ui.button(label='Confirm',style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        async with self.lock:
            if self.used or time.monotonic() >= self.expires_at:
                self._close()
                await respond(interaction,'Confirmation expired or already used; run the command again.')
                return
            self._close()  # Single use, including a failed transaction. A retry needs a new dry run.
            await interaction.response.defer(ephemeral=True)
            try:
                await self.apply()
            except (RegistryError,DatabaseError):
                await respond(interaction,'Operation was not applied or could not be acknowledged. Reload/status and generate a fresh confirmation before retrying.')
                return
            await respond(interaction,'Confirmed '+self.operation+'; runtime registry and audit persisted.')

    @discord.ui.button(label='Cancel',style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._check(interaction):
            self._close()
            await respond(interaction,'Cancelled; registry unchanged.')


class CompaniesGroup(app_commands.Group):
    def __init__(self,bot):
        super().__init__(name='companies',description='Inspect and manage approved employers',guild_only=True)
        self.bot=bot
        self.pending=set()

    @property
    def registry(self):
        return self.bot.service.registry

    async def _company(self,interaction,value,*,admin=False):
        if not await authorize(interaction,self.bot.settings,admin=admin):
            return None
        company=find_company(self.registry,value)
        if not company:
            await respond(interaction,'Company is not approved in the current runtime registry.')
        return company

    async def _write(self,interaction,action,message):
        await interaction.response.defer(ephemeral=True)
        try:
            await action()
        except (RegistryError,DatabaseError):
            await respond(interaction,'Registry operation failed; no cache update was acknowledged. Check status or reload before retrying.')
            return
        await respond(interaction,message)

    async def _confirmation(self,interaction,operation,action,summary):
        for view in tuple(self.pending):
            if view.used or time.monotonic()>=view.expires_at:
                view._close()
        if len(self.pending)>=MAX_CONFIRMATIONS:
            await respond(interaction,'Too many pending confirmations; cancel one or wait two minutes.')
            return
        view=RegistryConfirmation(self,interaction,operation,action)
        self.pending.add(view)
        await respond(interaction,summary+' Confirm within 120 seconds.',view=view)

    @app_commands.command(name='list',description='List approved employers (10 per page)')
    async def list_companies(self,interaction:discord.Interaction,priority:Optional[Priority]=None,
                             enabled:Optional[bool]=None,page:app_commands.Range[int,1,1000]=1):
        if not await authorize(interaction,self.bot.settings):return
        companies=[c for c in sorted(self.registry.list_companies(),key=lambda c:c.normalized_name)
                   if (priority is None or c.priority_category==priority) and (enabled is None or c.enabled==enabled)]
        pages=max(1,(len(companies)+9)//10)
        if page>pages:
            await respond(interaction,f'Page out of range: 1–{pages}.');return
        coverage={c['company_id']:c['status'] for c in self.registry.coverage()}
        lines=[('Registry unavailable; cached state only. ' if not self.registry.ready else '') + f'Approved companies — page {page}/{pages}; total {len(companies)}']
        lines += [f'{c.display_name} | {c.priority_category} | {"active" if c.enabled else "paused"} | {coverage[c.company_id]}' for c in companies[(page-1)*10:page*10]]
        await respond(interaction,'\n'.join(lines))

    @app_commands.command(name='add',description='Approve an employer; supplied URL remains unverified')
    async def add(self,interaction:discord.Interaction,name:app_commands.Range[str,1,100],priority:Priority,
                  careers_url:Optional[str]=None):
        if not await authorize(interaction,self.bot.settings,admin=True):return
        await interaction.response.defer(ephemeral=True)
        try:
            company = await self.registry.add(name,priority,careers_url or '')
        except (RegistryError,DatabaseError):
            await respond(interaction,'Unable to add company: check the name, priority and HTTPS URL. Registry status/reload can resolve a concurrent update.')
            return
        await respond(interaction,f'{company.display_name} is registered | {"active" if company.enabled else "paused"} | {company.priority_category}. '
                      'Changes persist in PostgreSQL without restart. Use /companies status for official coverage or /companies resume to reactivate.')

    @app_commands.command(name='remove',description='Permanently remove an approved employer after confirmation')
    async def remove(self,interaction:discord.Interaction,company:str):
        c=await self._company(interaction,company,admin=True)
        if not c:return
        revision=self.registry.revision
        await self._confirmation(interaction,'remove '+c.display_name,
            lambda:self.registry.remove(c.company_id,expected_revision=revision),
            'Permanently remove '+c.display_name+'? Audit and seen-job history are retained.')

    @app_commands.command(name='pause',description='Pause an employer without deleting metadata')
    async def pause(self,interaction:discord.Interaction,company:str):
        c=await self._company(interaction,company,admin=True)
        if c:await self._write(interaction,lambda:self.registry.pause(c.company_id),'Company paused; future output is excluded.')

    @app_commands.command(name='resume',description='Resume a paused approved employer')
    async def resume(self,interaction:discord.Interaction,company:str):
        c=await self._company(interaction,company,admin=True)
        if c:await self._write(interaction,lambda:self.registry.resume(c.company_id),'Company resumed with existing aliases and board verification intact.')

    @app_commands.command(name='priority',description='Change current priority while retaining imported priority')
    async def priority(self,interaction:discord.Interaction,company:str,priority:Priority):
        c=await self._company(interaction,company,admin=True)
        if c:await self._write(interaction,lambda:self.registry.update_priority(c.company_id,priority),'Current priority updated; original imported priority preserved.')

    @app_commands.command(name='status',description='Show evidence-backed employer details')
    async def status(self,interaction:discord.Interaction,company:str):
        c=await self._company(interaction,company)
        if not c:return
        boards=', '.join(b.source+'/'+b.board_id for b in c.boards if b.enabled and b.verification_status=='verified') or 'None verified'
        status=next(x['status'] for x in self.registry.coverage() if x['company_id']==c.company_id)
        await respond(interaction,f'{c.display_name}\nID: {c.company_id}\nCurrent priority: {c.effective_priority}\nOriginal imported priority: {c.original_priority}\nEnabled: {c.enabled}\nAliases: '+(', '.join(a.name for a in c.aliases)[:250] or 'None verified')+
            f'\nOfficial careers URL: {(c.careers_url or "Unknown")[:250]}\nSubmitted URL (unverified): {(c.pending_careers_url or "None")[:250]}\nVerified ATS mappings: {boards[:250]}\nCoverage: {status}\nLast verification: {c.verified_at or next((b.verified_at for b in c.boards if b.enabled),None) or "Unknown"}\nBoard health: {company_health(self.bot,c.company_id)}\nLimitations: verification is point-in-time; general-source discovery is not guaranteed.')

    @app_commands.command(name='coverage',description='Summarize runtime coverage separately from source health')
    async def coverage(self,interaction:discord.Interaction):
        if not await authorize(interaction,self.bot.settings):return
        counts=coverage_summary(self.registry)
        failures=[f'{s.name}: {self.bot.store.status(s.name).consecutive_failures} failures' for s in self.bot.service.sources if self.bot.store.status(s.name).consecutive_failures]
        await respond(interaction,('Runtime company coverage' if self.registry.ready else 'Registry unavailable; cached coverage only')+'\n'+'\n'.join(f'{k}: {v}' for k,v in counts.items())+
            '\nVerified integration is not current board health. Per-board health: '+company_health(self.bot)+'\nSource failures: '+('; '.join(failures) or 'None recorded'))

    @app_commands.command(name='import',description='Dry-run sanitized JSON attachment; confirmation required')
    async def import_companies(self,interaction:discord.Interaction,attachment:discord.Attachment):
        if not await authorize(interaction,self.bot.settings,admin=True):return
        if attachment.size>MAX_IMPORT_BYTES:
            await respond(interaction,'Attachment exceeds 256 KiB.');return
        await interaction.response.defer(ephemeral=True)
        try:
            records=parse_import(await attachment.read(),self.registry)
        except (RegistryError,discord.HTTPException):
            await respond(interaction,'Import rejected: malformed, oversized, duplicate, private or unverified alias data. Registry unchanged.');return
        revision=self.registry.revision
        ids={c.company_id for c in self.registry.list_companies()}
        adds=sum(r['company_id'] not in ids for r in records)
        await self._confirmation(interaction,'merge import',
            lambda:self.registry.import_data(records,expected_revision=revision),
            f'Dry run: {len(records)} records; {adds} additions, {len(records)-adds} updates, 0 removals. No database changes yet. New official mappings remain pending.')

    @app_commands.command(name='export',description='Export the current sanitized runtime registry')
    async def export_companies(self,interaction:discord.Interaction):
        if not await authorize(interaction,self.bot.settings,admin=True):return
        if not self.registry.ready:
            await respond(interaction,'Registry unavailable; refusing to export stale state.');return
        await interaction.response.defer(ephemeral=True)
        payload=json.dumps(self.registry.export_data(),ensure_ascii=False,indent=2).encode('utf-8')
        if len(payload)>MAX_IMPORT_BYTES or len(self.registry.list_companies())>MAX_IMPORT_RECORDS:
            await respond(interaction,'Registry exceeds supported attachment round-trip limits; use a controlled local export.');return
        await respond(interaction,'Sanitized runtime registry; no credentials or recruiter data.',
                      file=discord.File(io.BytesIO(payload),filename='jobbot_companies.json'))
