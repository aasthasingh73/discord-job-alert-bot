"""Leased discovery, per-scope baselines, and a durable, fenced notification outbox."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
import hashlib
import logging
from collections import defaultdict

from .delivery import DeliveryResult
from .formatting import job_embed
from .history_store import HistoryStore, LEASE_SECONDS
from .job_history import HistoryPlan, scope_key, source_key, restore_job, HistoryConflict, deduplicate_jobs
from .models import MatchClassification
from .personal_policy import ranking_key
from .routing import route_jobs, channel_region
from .service import sort_jobs
from .store import DatabaseError
from .util import utcnow

log=logging.getLogger(__name__)
MIN_WINDOW=timedelta(minutes=65)
MAX_WINDOW=timedelta(hours=24)
MAX_POSTS_PER_WATCH=15
ENRICH_BUDGET_PER_RUN=25
OUTAGE_NOTICE_AFTER=3


@dataclass
class RunReport:
    watches:int=0
    posted:int=0
    baselined:int=0
    errors:dict[str,str]=field(default_factory=dict)
    db_ops:int=0
    discovered:int=0
    observed:int=0
    rejected:int=0
    pending:int=0
    retryable:int=0
    unknown:int=0
    suppressed:int=0
    skipped:bool=False
    completed:bool=False


def window_for(last_ok,now):
    return MIN_WINDOW if last_ok is None else max(MIN_WINDOW,min(MAX_WINDOW,now-last_ok+timedelta(minutes=5)))


class Poller:
    def __init__(self,service,store,publisher,settings=None):
        self.service,self.store,self.publisher,self.settings=service,store,publisher,settings
        self.history=HistoryStore(store.backend)
        self.store._delivery_history=self.history
        self.last_run_at=None;self.last_completed_at=None;self.last_report=None
        self._lock=asyncio.Lock()

    def watches(self):
        return [w for w in self.store.enabled_watches() if
            (not self.settings or not self.settings.discord_guild_id or w.guild_id==self.settings.discord_guild_id)
            and (not w.managed_region or channel_region(self.settings,w.channel_id)==w.managed_region)]

    def _health_prefix(self,watch,source):
        return f'{watch.guild_id}:{watch.managed_region or watch.id}:{watch.query.cache_key}:{source}:'

    def _due(self,watch,source,now,unit=None):
        prefix=self._health_prefix(watch,source)
        rows=[h for h in self.history.state['health'].values() if h['scope'].startswith(prefix) and (unit is None or h['unit']==unit)]
        return not rows or any(datetime.fromisoformat(h['next_eligible_at'])<=now for h in rows)

    async def _maintain_cycle_lease(self,errors):
        while True:
            await asyncio.sleep(LEASE_SECONDS/3)
            try:await self.history.renew(utcnow())
            except Exception as exc:
                errors.append(type(exc).__name__)
                log.error('poll lease renewal unavailable (%s); unpersisted delivery will stop',type(exc).__name__)
                return

    async def run_once(self):
        report=RunReport();before=self.store.ops
        if self._lock.locked():report.skipped=True;return report
        if not self.store.all_watches() and self.history.memory:return report
        async with self._lock:
            now=utcnow();self.last_run_at=now
            acquired=False;lease_task=None;lease_errors=[]
            try:
                acquired=await self.history.acquire_cycle(now)
                if not acquired:report.skipped=True;return report
                self.service.clear_policy_cache()
                lease_task=asyncio.create_task(self._maintain_cycle_lease(lease_errors))
                if not self.history.memory:
                    await self.service.registry.reload()
                    await self.store.refresh_watches()
                self.last_completed_at=self.last_completed_at or self.history.last_completed_at
                watches=self.watches();report.watches=len(watches)
                if not self.service.registry.ready:
                    report.errors['registry']='registry unavailable; delivery deferred'
                    return report
                plan=HistoryPlan(self.history.state,now)
                def baseline_company(job):
                    return job.company_id if self.service.registry.lookup(job.company_identity or job.company) else '__open_international__'
                previous_baselines=set(plan.state['baselines'])
                prior_index=dict(plan.index)
                accepted_by_watch=[];budget=ENRICH_BUDGET_PER_RUN
                attempted=set();failed={};source_units=defaultdict(list)
                lease_refreshed_at = now
                for watch in watches:
                    if lease_errors:raise HistoryConflict('background lease renewal failed')
                    checkpoint = utcnow()
                    if (checkpoint - lease_refreshed_at).total_seconds() >= LEASE_SECONDS / 3:
                        await self.history.renew(checkpoint)
                        lease_refreshed_at = checkpoint
                    windows={s.name:window_for(self.store.status(s.name).last_ok_at,now) for s in self.service.sources}
                    collected=await self.service.collect(watch.query,windows,now=now,scheduled=True,
                        sources_due=lambda s:self._due(watch,s,now),
                        board_due=lambda s,b:self._due(watch,s,now,b))
                    attempted |= collected.attempted
                    failed.update({name:'partial or unavailable' for name in collected.errors})
                    for job in collected.observed_jobs:
                        await asyncio.sleep(0)
                        plan.observe(self.service.assess(job))
                    enriched=await self.service.enrich(collected.jobs,watch.query,budget=budget,now=now)
                    budget=max(0,budget-min(budget,sum(j.needs_detail for j in collected.jobs)))
                    for job in [*enriched.accepted,*enriched.rejected]:
                        await asyncio.sleep(0)
                        if self.service.registry.accept_discovery(job):plan.observe(self.service.assess(job))
                    accepted=route_jobs(await self.service.final_jobs_async(enriched.accepted,watch.query,now=now),watch,self.settings)
                    # Baseline eligibility ignores publication age; otherwise an old initial
                    # listing could acquire a pending row on its second observation.
                    initial_keys=set()
                    for source,units in collected.scans.items():
                        for unit in units:
                            for raw in unit.jobs:
                                approved=self.service.registry.accept_discovery(raw)
                                if approved and scope_key(watch,source,unit.scope,baseline_company(approved)) not in previous_baselines:
                                    initial_keys.add(source_key(approved))
                    initial=[j for j in collected.observed_jobs if source_key(j) in initial_keys]
                    changed=[]
                    for candidate in collected.observed_jobs:
                        await asyncio.sleep(0)
                        old_id=prior_index.get(source_key(candidate))
                        old=self.history.state['jobs'].get(old_id) if old_id else None
                        if old is None or candidate.needs_detail:continue
                        previous=restore_job(old['payload'])
                        previously_eligible=route_jobs(await self.service.final_jobs_async([previous],watch.query,now=now),watch,self.settings)
                        eligibility_suppressed=any(n['job_id']==old_id and n['channel_id']==watch.channel_id and
                            n['state']=='SUPPRESSED' and n.get('reason')=='eligibility' for n in self.history.state['notifications'].values())
                        if not previously_eligible or eligibility_suppressed:changed.append(candidate)
                    accepted=sort_jobs(deduplicate_jobs([
                        *accepted,*route_jobs(await self.service.final_jobs_async([*initial,*changed],watch.query,now=now),watch,self.settings)]))
                    accepted_keys={source_key(j) for j in accepted}
                    provenance=defaultdict(list)
                    for source,units in collected.scans.items():
                        source_units[source].extend(units)
                        provider=self.service.source(source)
                        interval=max(provider.min_poll_interval_seconds,getattr(self.settings,'source_poll_intervals',{}).get(source,0)*60 if self.settings else 0)
                        for unit in units:
                            unit_interval=max(interval,unit.min_poll_interval_seconds)
                            # Board baselines concern their verified company; broad searches concern every active approved company.
                            companies=[unit.company_id] if unit.company_id else [c.company_id for c in self.service.registry.list_companies() if c.enabled] + ['__open_international__']
                            for company_id in companies:
                                key=scope_key(watch,source,unit.scope,company_id)
                                if unit.complete and key not in plan.state['baselines']:
                                    plan.put('baselines',dict(id=key,source=source,unit=unit.scope,board=unit.board,company_id=company_id,
                                        watch_scope=self._health_prefix(watch,source),completed_at=now.isoformat()))
                            for raw in unit.jobs:
                                approved=self.service.registry.accept_discovery(raw)
                                if approved is None:continue
                                canonical=plan.index.get(source_key(approved))
                                if canonical:
                                    key=scope_key(watch,source,unit.scope,baseline_company(approved))
                                    provenance[plan.root(canonical)].append(key in previous_baselines or unit.new_items_only)
                            health_scope=self._health_prefix(watch,source)+unit.scope
                            hid=hashlib.sha256(health_scope.encode()).hexdigest()
                            old=plan.state['health'].get(hid,{})
                            if unit.cached:
                                if not old:
                                    siblings=[h for h in plan.state['health'].values() if h['source']==source and h['unit']==unit.scope]
                                    origin=max(siblings,key=lambda h:h.get('last_attempt_at') or '',default={})
                                    plan.put('health',dict(origin,id=hid,scope=health_scope,source=source,unit=unit.scope,
                                        board=unit.board,company_id=unit.company_id,
                                        last_attempt_at=origin.get('last_attempt_at'),last_success_at=origin.get('last_success_at'),
                                        last_complete_at=origin.get('last_complete_at'),last_failure_at=origin.get('last_failure_at'),
                                        consecutive_failures=origin.get('consecutive_failures',0),rate_limited=origin.get('rate_limited',False),
                                        next_eligible_at=origin.get('next_eligible_at',(now+timedelta(seconds=unit_interval)).isoformat()),
                                        fetched=len(unit.jobs),accepted=sum(source_key(j) in accepted_keys for j in unit.jobs),
                                        status=origin.get('status','cached')))
                                continue
                            failure=not unit.complete or bool(unit.error)
                            count=old.get('consecutive_failures',0)+1 if failure else 0
                            delay=max(unit_interval,min(3600,60*2**min(count-1,6)) if failure else 0,unit.retry_after or 0)
                            plan.put('health',dict(id=hid,scope=health_scope,source=source,unit=unit.scope,board=unit.board,
                                company_id=unit.company_id,last_attempt_at=now.isoformat(),
                                last_success_at=old.get('last_success_at') if failure else now.isoformat(),
                                last_complete_at=old.get('last_complete_at') if failure else now.isoformat(),
                                last_failure_at=now.isoformat() if failure else old.get('last_failure_at'),
                                consecutive_failures=count,rate_limited=unit.blocked,next_eligible_at=(now+timedelta(seconds=delay)).isoformat(),
                                fetched=len(unit.jobs),accepted=sum(source_key(j) in accepted_keys for j in unit.jobs),
                                status='partial' if failure and unit.jobs else 'failed' if failure else 'complete',
                                health_kind=unit.health_kind or ('partial' if failure and unit.jobs else 'failed' if failure else 'empty' if not unit.jobs else 'complete')))
                    for job in accepted:
                        if getattr(self.service.source(job.source), 'requires_validated_alert', False) and job.delivery_evidence_uncertain:
                            continue
                        canonical=plan.index.get(source_key(job))
                        if canonical is None:continue
                        root=plan.root(canonical)
                        if plan.email_duplicate_uncertain(root,watch.channel_id):
                            continue
                        # Any established, successful provenance can authorize a genuinely new discovery.
                        baseline=not any(provenance.get(root,[]))
                        legacy=(watch.channel_id,job.uid) in self.history.legacy
                        before_rows=len(plan.state['notifications'])
                        plan.queue(root,watch,baseline=baseline,legacy=legacy)
                        if baseline and len(plan.state['notifications'])>before_rows:report.baselined+=1
                    report.rejected+=sum(len(u.jobs) for units in collected.scans.values() for u in units)-len(accepted)
                # Merge lineage suppresses duplicates even when strong evidence arrives after separate discoveries.
                groups=defaultdict(list)
                for n in plan.state['notifications'].values():groups[(plan.root(n['job_id']),n['channel_id'])].append(n)
                for rows in groups.values():
                    durable=any(n['state'] in {'DELIVERED','DELIVERY_UNKNOWN'} for n in rows)
                    keep=min(rows,key=lambda n:n['id'])
                    for n in rows:
                        if n['state'] in {'PENDING','RETRYABLE'} and (durable or n['id']!=keep['id']):
                            plan.put('notifications',dict(n,state='SUPPRESSED',reason='merged duplicate'))
                active_prefixes=tuple(self._health_prefix(w,s.name) for w in watches for s in self.service.sources)
                inactive=[h for h in plan.state['health'].values() if not h['scope'].startswith(active_prefixes)] if active_prefixes else list(plan.state['health'].values())
                active=sorted((h for h in plan.state['health'].values() if h not in inactive),key=lambda h:h.get('last_attempt_at') or '',reverse=True)
                for h in [*inactive,*active[2000:]]:
                    plan.state['health'].pop(h['id'],None);plan.changes['health'][h['id']]=None
                if lease_errors:raise HistoryConflict('background lease renewal failed')
                await self.history.renew(utcnow())
                await self.history.flush(plan.changes,utcnow())
                for source in self.service.sources:
                    if hasattr(source, 'acknowledge_observed'):
                        await source.acknowledge_observed(self.history.state)
                report.discovered=plan.new_jobs;report.observed=len(self.history.state['observations'])
                await self._deliver(report)
                await self._update_status(attempted,failed,now,watches,source_units)
                await self.store.prune_if_due()
                report.errors=failed;report.completed=True;self.last_completed_at=utcnow()
            except asyncio.CancelledError:
                log.info('poll cancelled; durable claims recover conservatively')
                raise
            except (DatabaseError,HistoryConflict) as exc:
                log.error('poll persistence unavailable (%s); delivery stopped',type(exc).__name__)
                report.errors['persistence']='unavailable; no unpersisted work sent'
                self.history.ready=False
            except Exception as exc:
                log.error('poll failed (%s); durable outbox retained',type(exc).__name__)
                report.errors['poll']='unexpected failure; outbox retained'
            finally:
                if lease_task is not None:
                    lease_task.cancel()
                    try:await lease_task
                    except asyncio.CancelledError:pass
                self.service.clear_policy_cache()
                if acquired:
                    try:await asyncio.shield(self.history.release_cycle(self.last_completed_at if report.completed else None))
                    except Exception:log.error('cycle lease release failed; expiry will recover it')
                report.db_ops=self.store.ops-before
                counts=self.history.summary()
                report.pending=counts.get('PENDING',0)+counts.get('PROCESSING',0)
                report.retryable=counts.get('RETRYABLE',0);report.unknown=counts.get('DELIVERY_UNKNOWN',0)
                report.suppressed=counts.get('SUPPRESSED',0)
                self.last_report=report
            return report

    async def _deliver(self,report):
        now=utcnow()
        notifications=self.history.state['notifications']
        managed_channels={w.channel_id for w in self.watches() if w.managed_region}
        def canonical(job_id):
            seen=set()
            while job_id not in seen:
                seen.add(job_id)
                target=self.history.state['jobs'].get(job_id,{}).get('redirect_to')
                if not target:return job_id
                job_id=target
            return job_id
        # Include expired claims in recovery even when nothing new was fetched.
        channels=sorted({n['channel_id'] for n in notifications.values() if n['state'] in {'PENDING','RETRYABLE','PROCESSING'}})
        for channel in channels:
            if not self.service.registry.ready:return
            rows=await self.history.claim(now,MAX_POSTS_PER_WATCH,channel)
            if not rows:continue
            ready=[];suppressed=[];uncertain=[]
            for n in rows:
                record=self.history.state['jobs'][n['job_id']]
                while record.get('redirect_to'):record=self.history.state['jobs'][record['redirect_to']]
                if channel in managed_channels and any(
                    other['channel_id'] in managed_channels and other['channel_id'] != channel
                    and other['guild_id'] == n['guild_id'] and canonical(other['job_id']) == record['id']
                    and (other['state'] in {'DELIVERED','DELIVERY_UNKNOWN'}
                         or other['state']=='PROCESSING' and other.get('dispatch_started'))
                    for other in notifications.values()):
                    suppressed.append(n);continue
                job=restore_job(record['payload'])
                if job.delivery_evidence_uncertain:uncertain.append(n);continue
                job=self.service.assess(job)
                eligible=[w for w in self.watches() if w.channel_id==channel and w.guild_id==n['guild_id'] and
                    route_jobs(await self.service.final_jobs_async([job],w.query),w,self.settings)]
                if not eligible or job.match_classification==MatchClassification.REJECTED:
                    suppressed.append(n);continue
                job=replace(job,canonical_job_id=record['id'],first_seen_at=datetime.fromisoformat(record['first_seen_at']),
                            last_seen_at=datetime.fromisoformat(record['last_seen_at']),
                            notification_label='Newly eligible or discovered vacancy; not a claim of a new posting date')
                ready.append((n,eligible[0],job))
            await self.history.update_claims(suppressed,utcnow(),state='SUPPRESSED',error='current eligibility/configuration')
            await self.history.update_claims(uncertain,utcnow(),state='RETRYABLE',error='insufficient compact evidence')
            ready.sort(key=lambda item:ranking_key(item[2]))
            groups=[]
            if hasattr(self.publisher,'deliver_group'):
                current=[];length=0
                for item in ready:
                    size=len(job_embed(item[2]))
                    if current and (len(current)>=10 or length+size>6000 or item[1].id!=current[0][1].id):groups.append(current);current=[];length=0
                    current.append(item);length+=size
                if current:groups.append(current)
            elif ready:groups=[ready]  # Compatibility for existing fake/custom publishers with an atomic boolean result.
            for group in groups:
                records=[item[0] for item in group];watch=group[0][1];jobs=[item[2] for item in group]
                if not self.service.registry.ready:
                    await self.history.update_claims(records,utcnow(),state='RETRYABLE',error='registry unavailable');return
                await self.history.renew(utcnow())
                # Fence an acknowledged dispatch intent BEFORE crossing the Discord boundary.
                await self.history.update_claims(records,utcnow(),dispatch=True)
                try:
                    if hasattr(self.publisher,'deliver_group'):
                        result=await self.publisher.deliver_group(watch,jobs)
                    else:
                        more=sum(n['state']=='PENDING' and n['channel_id']==channel for n in self.history.state['notifications'].values())
                        sent=await self.publisher.post_jobs(watch,jobs,more)
                        result=DeliveryResult('DELIVERED' if sent else 'RETRYABLE',error=None if sent else 'publisher reported no delivery')
                except asyncio.CancelledError:
                    try:await asyncio.shield(self.history.update_claims(records,utcnow(),state='DELIVERY_UNKNOWN',error='cancelled after dispatch intent'))
                    finally:raise
                except Exception as exc:
                    result=DeliveryResult('DELIVERY_UNKNOWN',error='ambiguous publisher '+type(exc).__name__)
                suppressed_ids=set(result.suppressed_ids)
                blocked=[n for n,_,job in group if job.canonical_job_id in suppressed_ids]
                sent_rows=[n for n,_,job in group if job.canonical_job_id not in suppressed_ids]
                await self.history.update_claims(blocked,utcnow(),state='SUPPRESSED',error='final publisher eligibility')
                await self.history.update_claims(sent_rows,utcnow(),state=result.state,message_id=result.message_id,
                                                error=result.error,retry_after=result.retry_after)
                if result.state=='DELIVERED':report.posted+=len(sent_rows)

    async def _update_status(self,attempted,failed,now,watches,units=None):
        for name in attempted:
            status=self.store.status(name)
            scans=(units or {}).get(name,[])
            if scans and all(unit.cached for unit in scans):continue
            if name in failed:
                status.consecutive_failures+=1;status.last_error='partial or unavailable';status.last_error_at=now
                if status.consecutive_failures>=OUTAGE_NOTICE_AFTER and not status.notified:
                    status.notified=True;await self._announce_outage(name,None,watches)
            else:
                status.last_ok_at=now;status.consecutive_failures=0;status.last_error=None;status.notified=False
        if attempted:await self.store.save_statuses(attempted)

    async def _announce_outage(self,source,error,watches):
        text=f'Heads up: {source} has repeated incomplete/failed scans; healthy sources continue. Details are retained in status.'
        targets={self.settings.discord_status_channel_id} if self.settings and self.settings.discord_status_channel_id else {w.channel_id for w in watches}
        for channel in sorted(targets):
            try:await self.publisher.post_notice(channel,text)
            except Exception:log.warning('operational notice failed; no credentials logged')
