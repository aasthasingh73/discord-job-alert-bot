import asyncio
from dataclasses import replace, asdict
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from conftest import run, make_job
from jobbot.bot import JobBot
from jobbot.company_commands import parse_import, MAX_IMPORT_BYTES, coverage_summary
from jobbot.company_registry import CompanyRegistry, RegistryError, new_company
from jobbot.config import Settings
from jobbot.discord_safety import admin_allowed, safe_url
from jobbot.formatting import job_embed, chunk_embeds, MATCH_COLORS
from jobbot.http import HttpClient
from jobbot.models import MatchClassification as M
from jobbot.poller import Poller
from jobbot.publisher import DiscordPublisher
from jobbot.routing import route_jobs
from jobbot.service import JobService
from jobbot.store import Store, MemoryBackend, DatabaseError
from test_allowlist import Source, fresh
from test_company_registry import registry


def settings(**kwargs):
    values=dict(discord_token='mock',allow_memory_backend=True,discord_guild_id=1,
                discord_india_channel_id=10,discord_london_dublin_channel_id=20,discord_remote_channel_id=30,
                discord_control_channel_id=40,discord_status_channel_id=50,discord_admin_user_ids=(7,))
    values.update(kwargs)
    return Settings(**values)


class Interaction:
    def __init__(self,user=7,guild=1,channel=40,admin=False,owner=9):
        self.user=SimpleNamespace(id=user,guild_permissions=SimpleNamespace(administrator=admin))
        self.guild_id=guild;self.guild=SimpleNamespace(id=guild,owner_id=owner) if guild else None
        self.channel_id=channel;self.messages=[];self.done=False
        async def send(*args,**kwargs):
            self.done=True
            self.messages.append(dict(kwargs,content=kwargs.get('content',args[0] if args else '')))
        async def defer(**kwargs):self.done=True
        self.response=SimpleNamespace(send_message=AsyncMock(side_effect=send),defer=AsyncMock(side_effect=defer),is_done=lambda:self.done)
        self.followup=SimpleNamespace(send=AsyncMock(side_effect=send))
    def text(self):return '\n'.join(m['content'] or '' for m in self.messages)
    def embeds(self):return [e for m in self.messages for e in m.get('embeds',[])]


async def bot_fixture(*jobs,config=None,backend=None):
    r=await registry(backend)
    store=Store(r.backend);await store.start()
    bot=JobBot(config or settings(),store,JobService([Source('linkedin',list(jobs))],r),HttpClient())
    return bot


async def company_command(bot,command_name,interaction=None,**kwargs):
    interaction=interaction or Interaction()
    group=bot.tree.get_command('companies')
    await group.get_command(command_name).callback(group,interaction,**kwargs)
    return interaction


@pytest.mark.parametrize('kwargs',[
    {'discord_india_channel_id':20},{'discord_remote_channel_id':10},{'discord_status_channel_id':10},
    {'discord_control_channel_id':30},{'allow_memory_backend':False,'discord_guild_id':None},
    {'allow_memory_backend':False,'discord_remote_channel_id':None},
])
def test_invalid_configuration(kwargs):
    with pytest.raises(SystemExit):settings(**kwargs).validate_routing()


def test_local_optional_config_and_fallback_authorization():
    Settings(discord_token='mock',allow_memory_backend=True).validate_routing()
    cfg=settings(discord_admin_user_ids=())
    assert admin_allowed(Interaction(user=9),cfg)
    assert admin_allowed(Interaction(user=8,admin=True),cfg)
    assert not admin_allowed(Interaction(user=8),cfg)
    assert not admin_allowed(Interaction(user=7,guild=2,admin=True),cfg)
    assert not admin_allowed(Interaction(),replace(cfg,discord_guild_id=None))
    assert not admin_allowed(Interaction(user=9,admin=True),settings())  # Explicit list overrides owner/admin.


@pytest.mark.parametrize('command,kwargs',[
    ('add',dict(name='Denied Employer',priority='Watch')),('remove',dict(company='Amazon')),
    ('pause',dict(company='Amazon')),('resume',dict(company='Amazon')),
    ('priority',dict(company='Amazon',priority='Secondary')),('export',{}),
    ('import',dict(attachment=SimpleNamespace(size=1,read=AsyncMock(return_value=b'[]')))),
])
@pytest.mark.parametrize('user,guild,channel',[(8,1,40),(7,2,40),(7,None,40),(7,1,99)])
def test_administration_denied(command,kwargs,user,guild,channel):
    async def check():
        bot=await bot_fixture();before=bot.service.registry.export_data()
        interaction=await company_command(bot,command,Interaction(user,guild,channel),**kwargs)
        assert 'Access denied' in interaction.text()
        assert bot.service.registry.export_data()==before
        await bot.close()
    run(check())


def test_registry_handlers_and_original_priority_persistence():
    async def check():
        bot=await bot_fixture();r=bot.service.registry
        await company_command(bot,'add',name='New Employer',priority='Watch',careers_url='https://example.test/careers')
        c=r.lookup('New Employer');assert c and c.pending_careers_url and not c.careers_url and not c.boards
        assert bot.service.assess(fresh('linkedin','New Employer')).match_classification!=M.REJECTED
        await company_command(bot,'pause',company=c.company_id)
        assert r.lookup('New Employer') is None
        await company_command(bot,'resume',company=c.company_id)
        await company_command(bot,'priority',company=c.company_id,priority='Tier 1')
        c=r.lookup('New Employer');assert c.original_priority=='Watch' and c.current_priority=='Tier 1'
        reloaded=CompanyRegistry(r.backend);await reloaded.start('missing')
        assert reloaded.lookup('New Employer').current_priority=='Tier 1'
        assert reloaded.lookup('New Employer').pending_careers_url=='https://example.test/careers'
        listing=await company_command(bot,'list',page=1,priority='Tier 1',enabled=True)
        assert 'Tier 1' in listing.text() and len(listing.text())<=1900
        status=await company_command(bot,'status',company=c.company_id)
        assert 'pending' in status.text().lower() and 'Watch' in status.text()
        assert r.backend.registry_audit[-1]['operation']=='priority'
        await bot.close()
    run(check())


def test_removal_confirmation_bound_expiring_single_use_and_stale():
    async def check():
        bot=await bot_fixture();r=bot.service.registry
        result=await company_command(bot,'remove',company='Amazon')
        view=result.messages[-1]['view'];assert r.lookup('Amazon')
        await view.confirm.callback(Interaction(user=8));assert r.lookup('Amazon') and not view.used
        await view.confirm.callback(Interaction(guild=2));assert r.lookup('Amazon')
        await view.confirm.callback(Interaction(channel=99));assert r.lookup('Amazon')
        view.expires_at=0
        await view.confirm.callback(Interaction());assert r.lookup('Amazon') and view.used
        result=await company_command(bot,'remove',company='Amazon');view=result.messages[-1]['view']
        await r.add('Concurrent Employer','Watch')
        await view.confirm.callback(Interaction());assert r.lookup('Amazon')  # Stale operation cannot apply.
        result=await company_command(bot,'remove',company='Amazon');view=result.messages[-1]['view']
        await view.confirm.callback(Interaction());assert not r.lookup('Amazon')
        revision=r.revision;await view.confirm.callback(Interaction());assert r.revision==revision
        assert r.backend.registry_audit[-1]['operation']=='remove'
        await bot.close()
    run(check())


@pytest.mark.parametrize('payload',[
    b'bad',b'{}',b'[null]',b'[{"name":"X","priority":"Watch","email":"private@test"}]',
    b'[{"name":"X","priority":"Watch","token":"secret"}]',
    b'[{"name":"X","name":"Y","priority":"Watch"}]',
    b'[{"name":"X","priority":"Watch"},{"name":"x","priority":"Tier 1"}]',
    b'[{"name":"X","priority":"Watch","enabled":"yes"}]',
    b'[{"name":"X","priority":"Watch","careers_url":"javascript:alert(1)"}]',
    b'[{"name":"X","priority":"Watch","careers_url":"https://user:password@example.test"}]',
    b'x'*(MAX_IMPORT_BYTES+1),
])
def test_invalid_imports(payload):
    async def check():
        r=await registry();before=r.export_data()
        with pytest.raises(RegistryError):parse_import(payload,r)
        assert r.export_data()==before
    run(check())


def test_import_dry_run_merge_confirmation_export_round_trip_and_failure():
    async def check():
        bot=await bot_fixture();r=bot.service.registry
        payload=b'[{"name":"Imported Employer","priority":"Tier 2"}]'
        attachment=SimpleNamespace(size=len(payload),read=AsyncMock(return_value=payload))
        before=r.revision
        result=await company_command(bot,'import',attachment=attachment)
        assert r.revision==before and 'Dry run' in result.text()
        view=result.messages[-1]['view'];await view.confirm.callback(Interaction())
        assert r.lookup('Imported Employer') and len(r.list_companies())==107
        exported=await company_command(bot,'export');f=exported.messages[-1]['file']
        data=f.fp.getvalue();records=parse_import(data,r)
        assert len(records)==107 and b'DATABASE_URL' not in data and b'"recruiter":' not in data and b'"recruiter_email":' not in data and b'private@test' not in data
        await company_command(bot,'import',attachment=attachment)
        view=next(iter(bot.tree.get_command('companies').pending))
        snapshot=r.export_data();r.backend.save_registry=AsyncMock(side_effect=DatabaseError('simulated'))
        await view.confirm.callback(Interaction())
        assert r.export_data()==snapshot
        await bot.close()
    run(check())


@pytest.mark.parametrize('region,location,remote,expected',[
    ('INDIA','Bangalore, India',False,True),('LONDON_DUBLIN','London, UK',False,True),
    ('REMOTE_INDIA','Remote India',True,True),('REMOTE_INDIA','US-only',True,False),
    ('REMOTE_INDIA','Remote',True,False),('INDIA','London, UK',False,False),
    ('LONDON_DUBLIN','Bangalore, India; Dublin, Ireland',False,True),
])
def test_publisher_region_guard(region,location,remote,expected):
    async def check():
        bot=await bot_fixture();await bot.store.configure_regions(bot.settings)
        watch=next(w for w in bot.store.all_watches() if w.managed_region==region)
        channel=SimpleNamespace(guild=SimpleNamespace(id=1),send=AsyncMock())
        client=SimpleNamespace(get_channel=lambda _:channel)
        publisher=DiscordPublisher(client,bot.store,bot.service.registry,bot.settings)
        job=fresh('linkedin',location=location,remote=remote,description='3–5 years of professional experience.')
        await publisher.post_jobs(watch,[job],0)
        assert bool(channel.send.call_count) is expected
        if expected:
            assert channel.send.call_args.kwargs['allowed_mentions'].everyone is False
        await bot.close()
    run(check())


def test_managed_watches_idempotent_preserve_pause_users_and_multiregion():
    async def check():
        job=fresh('linkedin',location='Bangalore, India; Dublin, Ireland',description='3–5 years of professional experience.')
        bot=await bot_fixture(job)
        user=await bot.store.add_watch(guild_id=1,channel_id=99,role='software engineer',yoe_min=2,yoe_max=6,
            location='India',workplace='any',notify_role_id=None,created_by=7)
        await bot.store.configure_regions(bot.settings);ids={w.id for w in bot.store.all_watches()}
        india=next(w for w in bot.store.all_watches() if w.managed_region=='INDIA')
        await bot.store.set_enabled(india.id,False)
        await bot.store.configure_regions(bot.settings)
        assert {w.id for w in bot.store.all_watches()}==ids and not bot.store.get_watch(india.id).enabled
        assert bot.store.get_watch(user.id).managed_region is None
        await bot.store.set_enabled(india.id,True)
        publisher=SimpleNamespace(post_jobs=AsyncMock(return_value=True),post_notice=AsyncMock())
        poller=Poller(bot.service,bot.store,publisher,bot.settings)
        initial=bot.service.sources[0].jobs;bot.service.sources[0].jobs=[]
        await poller.run_once()  # Task 4: establish complete empty baselines before newly appearing jobs.
        bot.service.sources[0].jobs=initial
        await poller.run_once()
        channels={call.args[0].channel_id for call in publisher.post_jobs.call_args_list}
        assert 10 in channels and 20 not in channels and 30 not in channels
        assert bot.store.is_seen(10,job.uid)
        assert any(n['channel_id']==20 and n['state']=='SUPPRESSED' for n in poller.history.state['notifications'].values())
        before=publisher.post_jobs.call_count;await poller.run_once();assert publisher.post_jobs.call_count==before
        missing=replace(bot.settings,discord_india_channel_id=None)
        assert route_jobs([bot.service.assess(job)],india,missing)==[]
        await bot.close()
    run(check())


@pytest.mark.parametrize('kwargs,count',[
    ({'region':'India'},1),({'region':'London/Dublin'},1),({'region':'Remote India'},1),
    ({'region':'All'},3),({'company':'Microsoft'},1),({'region':'All','classification':'STRETCH_MATCH'},0),
    ({'region':'All','priority':'Tier 1'},1),
])
def test_manual_filters(kwargs,count):
    async def check():
        jobs=[fresh('linkedin','Microsoft',job_id='india',location='Bangalore, India',description='3–5 years experience.'),
              fresh('linkedin','Amazon',job_id='london',location='London, UK',description='3–5 years experience.'),
              fresh('linkedin','Adobe',job_id='remote',location='Remote India',remote=True,description='3–5 years experience.'),
              fresh('linkedin','Microsoft',job_id='staff',title='Staff Software Engineer',description='3–5 years experience.')]
        bot=await bot_fixture(*jobs);interaction=Interaction(channel=10)
        await bot.tree.get_command('jobs').callback(interaction,**kwargs)
        assert len(interaction.embeds())==count
        if kwargs.get('company'):assert 'Microsoft' in interaction.embeds()[0].description
        await bot.close()
    run(check())


def test_manual_paused_unknown_partial_and_status_no_secrets():
    from jobbot.sources.base import SourceError
    async def check():
        bot=await bot_fixture(fresh('linkedin'))
        jobs=bot.tree.get_command('jobs')
        unknown=Interaction(channel=10);await jobs.callback(unknown,company='Unapproved');assert 'not approved' in unknown.text()
        await bot.service.registry.pause(bot.service.registry.lookup('Amazon').company_id)
        paused=Interaction(channel=10);await jobs.callback(paused,company='Amazon');assert 'paused' in paused.text()
        failed=Source('bad',[])
        async def fail(*args):raise SourceError('bad','private-error-token')
        failed.fetch=fail;bot.service.sources.append(failed)
        result=Interaction(channel=10);await jobs.callback(result,region='All')
        assert 'unavailable' in result.text().lower() and 'private-error-token' not in result.text()
        status=Interaction();await bot.tree.get_command('botstatus').callback(status)
        assert '106 total' in status.text() and '105 active' in status.text()
        assert 'Board health:' in status.text() and 'PostgreSQL://' not in status.text()
        assert 'mock' not in status.text() and 'Polling interval' in status.text()
        await bot.close()
    run(check())


@pytest.mark.parametrize('url',['javascript:alert(1)','file:///secret','data:text/html,secret','https://user:pass@example.test','https://x.test/\n@everyone','https://x.test/<bad>'])
def test_unsafe_urls(url):assert safe_url(url) is None


@pytest.mark.parametrize('match',['HIGH_MATCH','GOOD_MATCH','STRETCH_MATCH','NEEDS_REVIEW'])
def test_alert_fields_colors_and_safety(match):
    job=make_job(title='@everyone '+('X'*500),company='@here',location='London, UK',company_priority='Tier 1',
                 match_classification=M(match),target_regions=('LONDON_DUBLIN',),posted_at=None,
                 official_application_url='https://jobs.example.test/apply',official_application_verified=True)
    embed=job_embed(job);payload=embed.to_dict()
    assert len(embed.title)<=200 and embed.colour.value==MATCH_COLORS[match]
    assert embed.url=='https://jobs.example.test/apply'
    assert '@everyone' not in embed.title and '@here' not in embed.description
    assert 'Experience: Not published — review required' in embed.description
    fields={f['name']:f['value'] for f in payload['fields']}
    assert fields['Published posting date']=='Not published'
    assert fields['Source / Job ID'].endswith('/ 1')
    assert fields['Sponsorship / Work authorization']=='Unverified · Unverified'
    assert all(len(f['value'])<=1024 for f in payload['fields']) and len(embed)<=6000
    unknown=job_embed(replace(job,official_application_verified=False));assert unknown.url==job.url
    assert any(f.name=='Listing link' for f in unknown.fields)
    with pytest.raises(ValueError):job_embed(replace(job,match_classification=M.REJECTED))


def test_configuration_environment_values_and_no_sync(monkeypatch):
    from jobbot import config as module
    monkeypatch.setattr(module,'_load_dotenv',lambda:None)
    values={'DISCORD_TOKEN':'mock','ALLOW_MEMORY_BACKEND':'0','DISCORD_GUILD_ID':'1',
            'DISCORD_INDIA_CHANNEL_ID':'10','DISCORD_LONDON_DUBLIN_CHANNEL_ID':'20','DISCORD_REMOTE_CHANNEL_ID':'30',
            'DISCORD_CONTROL_CHANNEL_ID':'','DISCORD_STATUS_CHANNEL_ID':'','DISCORD_ADMIN_USER_IDS':'7, 8',
            'SYNC_COMMANDS':'0','DEV_GUILD_ID':'1'}
    for key,value in values.items():monkeypatch.setenv(key,value)
    config=Settings.from_env()
    assert config.discord_admin_user_ids==(7,8) and not config.sync_commands and config.dev_guild_id==1
    monkeypatch.setenv('DISCORD_REMOTE_CHANNEL_ID','not-an-id')
    with pytest.raises(SystemExit,match='positive Discord ID'):Settings.from_env()
    monkeypatch.setenv('DISCORD_REMOTE_CHANNEL_ID','30');monkeypatch.setenv('DISCORD_ADMIN_USER_IDS','7,bad')
    with pytest.raises(SystemExit,match='comma-separated'):Settings.from_env()


def test_import_new_verification_claims_stay_pending_and_record_limit():
    from jobbot.company_registry import CareerBoard
    from test_company_registry import STAMP
    async def check():
        r=await registry()
        c=replace(new_company('Pending Board Employer','Watch'),boards=(CareerBoard('ashby','unverified-employer',
            'https://example.test/careers','verified','User-supplied claim, not independent evidence',STAMP,True),))
        records=parse_import(json.dumps([asdict(c)]).encode(),r)
        assert records[0]['boards'][0]['enabled'] is False
        assert records[0]['boards'][0]['verification_status']=='pending'
        with pytest.raises(RegistryError):parse_import(json.dumps([{'name':f'C{i}','priority':'Watch'} for i in range(501)]).encode(),r)
        raw=asdict(c);raw['boards'][0]['recruiter_email']='private@example.test'
        with pytest.raises(RegistryError):parse_import(json.dumps([raw]).encode(),r)
    run(check())


def test_failed_add_leaves_cache_unchanged_and_oversized_not_downloaded():
    async def check():
        bot=await bot_fixture();r=bot.service.registry;snapshot=r.export_data()
        r.backend.save_registry=AsyncMock(side_effect=DatabaseError('simulated'))
        await company_command(bot,'add',name='Failed Employer',priority='Watch')
        assert r.export_data()==snapshot
        attachment=SimpleNamespace(size=MAX_IMPORT_BYTES+1,read=AsyncMock())
        await company_command(bot,'import',attachment=attachment)
        attachment.read.assert_not_awaited()
        await bot.close()
    run(check())


def test_runtime_coverage_counts_pause_and_unknown_health():
    async def check():
        bot=await bot_fixture();r=bot.service.registry
        before=coverage_summary(r)
        assert before==dict(total=106,active=106,paused=0,verified=34,general_source_only=7,pending=16,custom_required=49)
        await r.pause(r.lookup('Supabase').company_id)
        assert coverage_summary(r)['verified']==34 and coverage_summary(r)['paused']==1
        result=await company_command(bot,'coverage')
        assert 'not current board health' in result.text()
        assert bot.store.ops==r.backend.ops
        await bot.close()
    run(check())


def test_publish_rejection_missing_route_crossguild_and_registry_change():
    async def check():
        bot=await bot_fixture();await bot.store.configure_regions(bot.settings)
        watch=next(w for w in bot.store.all_watches() if w.managed_region=='INDIA')
        channel=SimpleNamespace(guild=SimpleNamespace(id=1),send=AsyncMock())
        client=SimpleNamespace(get_channel=lambda _:channel)
        publisher=DiscordPublisher(client,bot.store,bot.service.registry,bot.settings)
        await publisher.post_jobs(watch,[fresh('linkedin',match_classification=M.REJECTED)],0)
        channel.send.assert_not_awaited()
        missing=DiscordPublisher(client,bot.store,bot.service.registry,replace(bot.settings,discord_india_channel_id=None))
        await missing.post_jobs(watch,[fresh('linkedin')],0);channel.send.assert_not_awaited()
        client.get_channel=lambda _:None
        async def fetch(_):
            await bot.service.registry.pause(bot.service.registry.lookup('Amazon').company_id)
            return channel
        client.fetch_channel=fetch
        await publisher.post_jobs(watch,[fresh('linkedin')],0)
        channel.send.assert_not_awaited()
        await bot.close()
    run(check())


def test_operational_notices_use_status_channel_and_autocomplete_limit():
    async def check():
        bot=await bot_fixture();await bot.store.configure_regions(bot.settings)
        notices=AsyncMock()
        bot.poller.publisher=SimpleNamespace(post_notice=notices)
        await bot.poller._announce_outage('linkedin','private-error',bot.store.all_watches())
        assert notices.call_args.args[0]==50 and 'private-error' not in notices.call_args.args[1]
        autocomplete=next(p for p in bot.tree.get_command('jobs').parameters if p.name=='company').autocomplete
        # Discord represents this flag as bool; invoke the locally registered callback from the parameter.
        param=bot.tree.get_command('jobs')._params['company']
        choices=await param.autocomplete(Interaction(), '')
        assert len(choices)==25
        assert await param.autocomplete(Interaction(guild=2),'')==[]
        await bot.close()
    run(check())


def test_demo_uses_actual_handlers_and_publisher_without_live_sync():
    import importlib.util
    from pathlib import Path
    spec=importlib.util.spec_from_file_location('demo_discord',Path('scripts/demo_discord_interface.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    result=run(module.demonstrate())
    assert result['runtime_company_count']==108 and result['export_record_count']==108
    assert len(result['steps'])==16 and len(result['mock_channel_messages'])==3
    assert result['live_discord_messages']==0 and result['live_command_syncs']==0


def test_empty_export_import_is_safe_noop_merge():
    async def check():
        bot=await bot_fixture();r=bot.service.registry
        records=parse_import(b'[]',r);assert records==()
        before=r.export_data();await r.import_data(records);assert r.export_data()==before
        for c in tuple(r.list_companies()):await r.remove(c.company_id)
        exported=await company_command(bot,'export')
        assert parse_import(exported.messages[-1]['file'].fp.getvalue(),r)==()
        assert r.ready and not r.list_companies()
        await bot.close()
    run(check())
