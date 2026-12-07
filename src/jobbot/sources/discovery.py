"""Bound public discovery work without silently discarding requested role/location slices."""
import logging

log = logging.getLogger(__name__)


def request_batch(source, key, plan, limit):
    unique = []
    for item in plan:
        if item not in unique:
            unique.append(item)
    if len(unique) <= limit:
        return unique
    cursors = getattr(source, '_discovery_cursors', {})
    start = cursors.get(key, 0) % len(unique)
    selected = [unique[(start + offset) % len(unique)] for offset in range(limit)]
    cursors[key] = (start + limit) % len(unique)
    # Match the existing bounded query-cache scale rather than accumulating arbitrary user keys.
    if len(cursors) > 400:
        cursors = {key: cursors[key]}
    source._discovery_cursors = cursors
    log.info('%s discovery: %d request slices now, %d deferred; next uncached fetch rotates slices',
             source.name, limit, len(unique)-limit)
    return selected


async def scan_json_requests(source, key, plan, limit, url, parser, *, headers=None):
    """Each bounded public request slice owns its baseline and failure status."""
    import hashlib
    import json
    from .base import ScanUnit, SourceBatch
    from ..http import HttpError, BlockedError
    units = []
    for params in request_batch(source, key, plan, limit):
        scope = hashlib.sha256(json.dumps(params,sort_keys=True).encode()).hexdigest()[:24]
        unit = ScanUnit(scope)
        units.append(unit)
        try:
            kwargs = {'params':params}
            if headers: kwargs['headers'] = headers
            payload = await source.http.get_json(url, **kwargs)
            field = 'objects' if source.name=='instahyre' else 'jobs'
            if not isinstance(payload,dict) or not isinstance(payload.get(field),list):
                raise ValueError('invalid search response')
            unit.jobs = parser(payload)
        except (HttpError, ValueError, KeyError, TypeError) as exc:
            unit.complete = False
            unit.error = type(exc).__name__
            unit.blocked = isinstance(exc,BlockedError)
            unit.retry_after = getattr(exc,'retry_after',None)
            if unit.blocked: break
    return SourceBatch(units)
