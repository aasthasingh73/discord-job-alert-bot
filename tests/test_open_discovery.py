from dataclasses import asdict, replace
from html import escape
import json

import pytest
from conftest import make_job, run
from jobbot.company_registry import Alias, CompanyRegistry, new_company
from jobbot.models import MatchClassification, TargetRegion
from jobbot.service import JobService
from jobbot.store import MemoryBackend
from jobbot.personal_policy import evaluate_job
from jobbot.official_evidence import board_evidence
from jobbot.compensation import assess_compensation
from jobbot.job_history import compact_job,restore_job

STAMP='2026-12-10T00:00:00+00:00'

async def setup():
 b=MemoryBackend();r=CompanyRegistry(b)
 await b.save_registry([asdict(new_company('Approved','Watch'))],None,'bootstrap');await r.reload()
 return r,JobService([],r)

@pytest.mark.parametrize('location,remote,allowed',[
 ('Bengaluru, India',False,False),('London, UK',False,True),('Dublin, Ireland',False,True),
 ('Worldwide',True,True),('India',True,True),('US-only remote',True,False),
 ('United States, Remote',True,False),('London, Ontario, Canada',False,False),
])
def test_open_company_policy_revalidated_on_output(location,remote,allowed):
 async def check():
  r,s=await setup();j=make_job(source='remoteok' if remote else 'linkedin',company='New Startup',location=location,remote=remote,description='3–5 years of professional experience.')
  accepted=s.final_jobs([j]);assert bool(accepted)==allowed
  if allowed:
   assert TargetRegion.INDIA not in accepted[0].target_regions
   assert accepted[0].company_id
   assert r.filter_jobs(accepted)==accepted
   persisted=restore_job(compact_job(accepted[0]));assert s.final_jobs([persisted])
   assert not r.accept(j)
 run(check())


def test_pauses_removals_exclusions_and_unverified_boards_cannot_escape_gate():
 async def check():
  r,s=await setup()
  j=make_job(source='linkedin',company='Approved',location='Dublin, Ireland',description='3–5 years experience.')
  await r.pause(r.lookup('Approved').company_id);assert not s.final_jobs([j])
  await r.resume(r.lookup('Approved',enabled_only=False).company_id);assert s.final_jobs([j])
  await r.remove(r.lookup('Approved').company_id);await r.reload();assert not s.final_jobs([j])
  for company in ['Spreetail','Barracuda Networks','YipitData']:
   assert not s.final_jobs([replace(j,company=company)])
  assert not s.final_jobs([replace(j,company='Unknown',source='greenhouse',board_identifier='unknown')])
 run(check())


def test_duplicate_alias_add_is_status_only_and_persisted_without_restart():
 async def check():
  r,_=await setup();c=await r.add('6sense','Watch')
  await r.add_alias(c.company_id,'Sixth Sense','Owner requested common alias',STAMP)
  await r.pause(c.company_id);revision=r.revision
  assert not (await r.add('Sixth Sense','Tier 1')).enabled
  assert r.revision==revision and len(r.list_companies())==2
  loaded=CompanyRegistry(r.backend);await loaded.reload()
  assert loaded.lookup('Sixth Sense',enabled_only=False).company_id==c.company_id
  await loaded.resume(c.company_id);await r.reload();assert r.lookup('Sixth Sense')
 run(check())

@pytest.mark.parametrize('location,description,category',[
 ('Worldwide','3–5 years experience.','Worldwide remote'),
 ('India','3–5 years experience.','India-eligible remote'),
 ('Worldwide','3–5 years experience. Independent contractor position.','International contractor accessible from India'),
 ('US-only','3–5 years experience.','US-only remote'),
 ('UK-only','3–5 years experience.','UK-only remote'),
 ('Ireland-only','3–5 years experience.','Ireland-only remote'),
 ('Europe-only','3–5 years experience.','Other geographically restricted remote'),
])
def test_remote_classification(location,description,category):
 j=evaluate_job(make_job(location=location,description=description,remote=True))
 assert j.remote_classification==category
 if category.endswith('-only remote') or category.startswith('Other'):
  assert TargetRegion.REMOTE_INDIA not in j.target_regions

@pytest.mark.parametrize('description,minimum',[
 ('Base salary USD 120,000–150,000 annually.',120000),
 ('Base salary $100k–150k per year.',100000),
 ('US base salary USD 120,000–150,000 annually. Pay is location-adjusted.',None),
 ('Base salary USD 120,000–150,000 annually; compensation varies by location.',None),
 ('India base salary USD 100,000–130,000 annually; compensation varies by location.',100000),
 ('Contractor rate USD 100 per hour.',None),
])
def test_us_salary_band_never_assumed_for_india(description,minimum):
 j=assess_compensation(make_job(location='Worldwide',remote=True,description=description))
 assert j.annual_usd_min==minimum
 if minimum is not None:assert j.compensation_preference=='International remote USD 100k+'


def test_encoded_official_greenhouse_widget_evidence():
 props={'board':'6sense','errorText':'See all roles on our Greenhouse page.'}
 doc='<code-island data-props="'+escape(json.dumps(props),quote=True)+'"></code-island>'
 found=board_evidence(doc,'https://6sense.com/about-us/join-us')
 assert [(v['source'],v['board_id']) for v in found]==[('greenhouse','6sense')]
 assert not board_evidence(doc.replace('Greenhouse','other'),'https://example.com')


def test_structured_salary_does_not_override_foreign_band_disclaimer():
 j=assess_compensation(make_job(location='Worldwide',remote=True,salary_text='USD 120000–150000 annual',
                               description='The US base salary range is USD 120,000–150,000 annually.'))
 assert j.annual_usd_min is None


def test_managed_cross_watch_delivery_is_durable_and_deduplicated():
 from test_reliable_polling import setup as polling_setup
 from jobbot.models import Watch
 from jobbot.job_history import HistoryPlan
 from jobbot.util import utcnow
 async def check():
  p,source,r,store,publisher,watch=await polling_setup()
  # Use two existing regional destinations, both eligible for the same canonical role.
  watches=[Watch(100,1,10,'software engineer',2,6,'London, Dublin','any',managed_region='LONDON_DUBLIN'),
           Watch(101,1,20,'software engineer',2,6,'India','remote',managed_region='REMOTE_INDIA')]
  p.watches=lambda:watches
  from jobbot.config import Settings
  p.settings=Settings(discord_token='test',discord_guild_id=1,
                      discord_london_dublin_channel_id=10,discord_remote_channel_id=20)
  j=p.service.assess(make_job(source='linkedin',company='Acme',location='London, UK; India',remote=True,
                            description='3–5 years experience. Candidates based in India are eligible.'))
  await p.history.acquire_cycle(utcnow())
  plan=HistoryPlan(p.history.state,utcnow());root=plan.observe(j)
  for w in watches:plan.queue(root,w)
  await p.history.flush(plan.changes,utcnow())
  from jobbot.poller import RunReport
  await p._deliver(RunReport())
  assert len(publisher.messages)==1
  states=[n['state'] for n in p.history.state['notifications'].values()]
  assert sorted(states)==['DELIVERED','SUPPRESSED']
  await p._deliver(RunReport());assert len(publisher.messages)==1
  await p.history.release_cycle(None)
 run(check())

@pytest.mark.parametrize('zones,eligible', [([],True),([5.5],True),(['UTC+05:30'],True),([-5,0],False)])
def test_himalayas_explicit_geography_checks_india_timezone(zones,eligible):
 from jobbot.sources.remote_feeds import parse_himalayas
 job=parse_himalayas({'jobs':[dict(guid='job1',title='Software Engineer',companyName='New Startup',
  locationRestrictions=[],timezoneRestrictions=zones,applicationLink='https://himalayas.app/jobs/1',
  description='3–5 years experience.',employmentType='Contractor',minSalary=120000,maxSalary=160000,currency='USD',salaryPeriod='annual') ]})[0]
 assessed=evaluate_job(job)
 assert (TargetRegion.REMOTE_INDIA in assessed.target_regions)==eligible
 assert assessed.employment_classification=='Contractor'
 if eligible:assert assessed.annual_usd_min==120000
