"""Bounded, cache-only operational status; no per-company database queries."""
from datetime import timedelta
from .company_commands import coverage_summary
from .store import MemoryBackend
from .util import format_age, utcnow


def status_text(bot):
    now = utcnow()
    counts = coverage_summary(bot.service.registry)
    poller = bot.poller
    history = poller.history
    summary = history.summary()
    next_poll = getattr(getattr(bot, '_poll_loop', None), 'next_iteration', None)
    completed = poller.last_completed_at
    if next_poll is None and poller.last_run_at:
        next_poll = poller.last_run_at + timedelta(minutes=bot.settings.poll_interval_minutes)
    lines = [f'Polling interval: {bot.settings.poll_interval_minutes} minutes',
             f'Last completed poll: {completed.isoformat() if completed else "Not completed this session"}',
             f'Next scheduled poll: {next_poll.isoformat() if next_poll else "Not known yet"}',
             'Regional channels: '+', '.join(f'{r}={c or "not configured"}' for r,c in bot.settings.regional_channels().items()),
             'Missing configuration: '+(', '.join(bot.settings.missing_regional_config()) or 'None'),
             f'Registry readiness: {"ready" if bot.service.registry.ready else "unavailable; delivery deferred"}',
             f'Registry: {counts["total"]} total; {counts["active"]} active; {counts["paused"]} paused',
             f'Official coverage: {counts["verified"]} verified mappings; {counts["pending"]} pending; {counts["custom_required"]} custom required',
             f'Database mode: {"explicit development memory" if isinstance(bot.store.backend,MemoryBackend) else "PostgreSQL"}; statements: {bot.store.ops}',
             f'Watches: {len(bot.store.enabled_watches())} active / {len(bot.store.all_watches())} total',
             f'History: {summary["vacancies"]} vacancies; {summary["baselines"]} completed company/source scopes',
             f'Outbox: {summary.get("DELIVERED",0)} delivered; {summary.get("PENDING",0)+summary.get("PROCESSING",0)} pending; {summary.get("RETRYABLE",0)} retryable; {summary.get("DELIVERY_UNKNOWN",0)} ambiguous; {summary.get("SUPPRESSED",0)} suppressed; {summary.get("PERMANENT_FAILURE",0)} permanent failures']
    if poller.last_report:
        report = poller.last_report
        lines.append(f'Last cycle: {report.discovered} new; {report.posted} delivered; {len(report.errors)} errors; {report.db_ops} DB statements')
    health = list(history.state['health'].values())
    boards = [h for h in health if h.get('board')]
    lines.append(f'Board health: {sum(h["status"]=="complete" for h in boards)}/{len(boards)} complete scan scopes; {sum(h["status"]!="complete" for h in boards)} partial/failed')
    for source in bot.service.sources:
        status = bot.store.status(source.name)
        rows = [h for h in health if h['source']==source.name]
        lines.append(f'{source.name}: success {format_age(status.last_ok_at,now) if status.last_ok_at else "never"}; failures {status.consecutive_failures}; {sum(h["status"]!="complete" for h in rows)}/{len(rows)} incomplete scopes')
    # Discord's 2,000-character limit includes all dynamic registry/watch information.
    return '\n'.join(lines)[:1950]
