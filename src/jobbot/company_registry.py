"""Exact company identities, transactional runtime management and sanitized bootstrap data."""
from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from .models import Job
from .company_exclusions import is_excluded, permits_company

ATS_SOURCES = frozenset({'ashby', 'greenhouse', 'lever', 'smartrecruiters'})


class RegistryError(ValueError):
    pass


class RegistryConflict(RegistryError):
    """A different writer changed the registry. Reload before retrying."""


def normalize_company(value: str | None) -> str:
    # Keep punctuation significant: 'A.B' must not silently become 'AB'.
    if not isinstance(value, str):
        return ''
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def priority_category(value: str) -> str:
    for category in ('Tier 1', 'Tier 2', 'Watch', 'Opportunistic', 'Secondary'):
        if re.match(r'^' + re.escape(category) + r'(?:\b|$)', value, re.I):
            return category
    return 'Unknown'


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise RegistryError(f'{field} must be a nonempty string')
    return value


def _timestamp(value):
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            raise ValueError
    except (ValueError, AttributeError, TypeError):
        raise RegistryError('verification timestamp must include a timezone') from None
    return value


@dataclass(frozen=True, slots=True)
class Alias:
    name: str
    evidence: str
    verified_at: str

    def __post_init__(self):
        _text(self.name, 'alias'); _text(self.evidence, 'alias evidence'); _timestamp(self.verified_at)


@dataclass(frozen=True, slots=True)
class CareerBoard:
    source: str
    board_id: str
    careers_url: str = ''
    verification_status: str = 'pending'
    evidence: str = ''
    verified_at: str | None = None
    enabled: bool = False

    def __post_init__(self):
        from .discord_safety import safe_url
        if not isinstance(self.careers_url,str) or not isinstance(self.evidence,str):
            raise RegistryError('board URL and evidence must be strings')
        if self.verified_at is not None:
            _timestamp(self.verified_at)
        if self.careers_url and (safe_url(self.careers_url) is None or not self.careers_url.startswith('https://')):
            raise RegistryError('board career URL must be safe HTTPS')
        if self.source not in ATS_SOURCES or not re.fullmatch(r'[A-Za-z0-9_.-]+', self.board_id):
            raise RegistryError('unsupported ATS or invalid board identifier')
        if type(self.enabled) is not bool or self.verification_status not in {'pending', 'verified', 'conflict'}:
            raise RegistryError('invalid board status')
        if self.verification_status == 'verified':
            if not self.careers_url.startswith('https://'):
                raise RegistryError('verified board requires an official HTTPS careers URL')
            _text(self.evidence, 'board evidence'); _timestamp(self.verified_at)
        if self.enabled and self.verification_status != 'verified':
            raise RegistryError('only verified boards can be enabled')


@dataclass(frozen=True, slots=True)
class Company:
    company_id: str
    display_name: str
    normalized_name: str
    original_priority: str
    priority_category: str
    enabled: bool = True
    aliases: tuple[Alias, ...] = ()
    boards: tuple[CareerBoard, ...] = ()
    careers_url: str = ''
    verification_status: str = 'pending'
    verification_evidence: str = ''
    verified_at: str | None = None
    current_priority: str | None = None
    pending_careers_url: str = ''
    coverage_status: str = 'pending'
    coverage_evidence: str = ''
    official_poll_interval_minutes: int = 60

    @property
    def effective_priority(self):
        return self.current_priority if self.current_priority is not None else self.original_priority

    def __post_init__(self):
        from .discord_safety import safe_url
        if type(self.official_poll_interval_minutes) is not int or not 60 <= self.official_poll_interval_minutes <= 180:
            raise RegistryError('Official board interval must be 60–180 minutes')
        if any(not isinstance(value,str) for value in (self.careers_url,self.pending_careers_url,self.verification_evidence,self.coverage_evidence)):
            raise RegistryError('career metadata must contain strings')
        if self.verified_at is not None:
            _timestamp(self.verified_at)
        if self.current_priority is not None:
            _text(self.current_priority, 'current priority')
        if self.pending_careers_url and (safe_url(self.pending_careers_url) is None or not self.pending_careers_url.startswith('https://')):
            raise RegistryError('submitted career URL must be safe HTTPS')
        if self.coverage_status not in {'pending','custom_required','general_source_only','VERIFIED_OFFICIAL','VERIFIED_OFFICIAL_EMPTY','IMPLEMENTED_UNVERIFIED','GENERAL_SOURCE_ONLY','ACCESS_RESTRICTED','CUSTOM_INTEGRATION_REQUIRED','PENDING_RESEARCH'}:
            raise RegistryError('invalid coverage status')
        if self.coverage_status != 'pending' and not self.coverage_evidence.strip():
            raise RegistryError('coverage status requires evidence')
        if any(not isinstance(a, Alias) for a in self.aliases) or any(not isinstance(b, CareerBoard) for b in self.boards):
            raise RegistryError('invalid aliases or boards')
        object.__setattr__(self, 'aliases', tuple(self.aliases))
        object.__setattr__(self, 'boards', tuple(self.boards))
        _text(self.company_id, 'company ID'); _text(self.display_name, 'company name')
        _text(self.original_priority, 'priority')
        if self.normalized_name != normalize_company(self.display_name):
            raise RegistryError('normalized company name does not match display name')
        if self.priority_category != priority_category(self.effective_priority) or type(self.enabled) is not bool:
            raise RegistryError('invalid category or enabled status')
        if self.verification_status not in {'pending', 'verified', 'conflict'}:
            raise RegistryError('invalid company verification status')
        if self.careers_url or self.verification_status == 'verified':
            if safe_url(self.careers_url) is None or not self.careers_url.startswith('https://'):
                raise RegistryError('official careers URL must be safe HTTPS')
            _text(self.verification_evidence, 'careers evidence'); _timestamp(self.verified_at)


def new_company(name: str, priority: str) -> Company:
    _text(name, 'company name'); _text(priority, 'priority')
    normalized = normalize_company(name)
    return Company(str(uuid5(NAMESPACE_URL, 'jobbot:company:' + normalized)), name, normalized,
                   priority, priority_category(priority))


def validate_records(records, *, allow_empty=True) -> tuple[Company, ...]:
    if not isinstance(records, (list, tuple)) or (not records and not allow_empty):
        raise RegistryError('registry must be a nonempty array' if not allow_empty else 'registry must be an array')
    companies = []
    ids, names, boards = set(), set(), set()
    for raw in records:
        try:
            if isinstance(raw, Company):
                company = raw
            else:
                fields = dict(raw)
                fields['aliases'] = tuple(Alias(**a) for a in fields.get('aliases', []))
                fields['boards'] = tuple(CareerBoard(**b) for b in fields.get('boards', []))
                company = Company(**fields)
        except (TypeError, KeyError, AttributeError) as exc:
            raise RegistryError('invalid sanitized company record') from exc
        if company.company_id in ids:
            raise RegistryError('duplicate company ID')
        ids.add(company.company_id)
        for name in [company.normalized_name, *(normalize_company(a.name) for a in company.aliases)]:
            if not name or name in names:
                raise RegistryError('duplicate or ambiguous company name/alias')
            names.add(name)
        for board in company.boards:
            key = (board.source, board.board_id.casefold())
            if key in boards:
                raise RegistryError('duplicate board mapping')
            boards.add(key)
        companies.append(company)
    return tuple(companies)


def load_bootstrap(path: str | Path) -> tuple[Company, ...]:
    try:
        return validate_records(json.loads(Path(path).read_text(encoding='utf-8')), allow_empty=False)
    except (OSError, ValueError) as exc:
        raise RegistryError(f'cannot load bootstrap registry {path}: {exc}') from exc


def load_approved(path: str | Path) -> tuple[Company, ...]:
    try:
        records = json.loads(Path(path).read_text(encoding='utf-8'))
        if not isinstance(records, list) or not records:
            raise RegistryError('approved input must contain a nonempty company list')
        if any(not isinstance(r, dict) or set(r) != {'name', 'priority'} for r in records):
            raise RegistryError('approved input must contain only name and priority')
        return validate_records([new_company(r['name'], r['priority']) for r in records], allow_empty=False)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise RegistryError(f'invalid approved input: {exc}') from exc


class CompanyRegistry:
    """Single bot process cache; all writes use backend revision compare-and-swap.

    Readers see an immutable snapshot. Output and mutations share a lock, so removal
    cannot commit between a final membership check and its associated send.
    """
    def __init__(self, backend):
        self.backend = backend
        self._companies: tuple[Company, ...] = ()
        self._names: dict[str, Company] = {}
        self.revision: int | None = None
        self.ready = False
        self._removed_names = set()
        self._lock = asyncio.Lock()

    def _install(self, revision, companies):
        self._companies = companies
        self._names = {n: c for c in companies for n in
                       [c.normalized_name, *(normalize_company(a.name) for a in c.aliases)]}
        self.revision, self.ready = revision, True

    async def start(self, bootstrap: str | Path):
        async with self._lock:
            self._removed_names = await self.backend.removed_company_names()
            state = await self.backend.load_registry()
            if state is None:
                companies = tuple(c for c in load_bootstrap(bootstrap) if permits_company(c))
                if not companies:raise RegistryError('Bootstrap contains no permitted company identities')
                try:
                    revision = await self.backend.save_registry([asdict(c) for c in companies], None, 'bootstrap')
                except RegistryConflict:
                    state = await self.backend.load_registry()
                    if state is None:
                        raise
                else:
                    self._install(revision, companies)
                    return
            self._install(state[0], validate_records(state[1]))

    async def reload(self):
        async with self._lock:
            try:
                self._removed_names = await self.backend.removed_company_names()
                state = await self.backend.load_registry()
                if state is None:
                    raise RegistryError('runtime registry has not been initialized')
                self._install(state[0], validate_records(state[1]))
            except Exception:
                self.ready = False
                raise

    def list_companies(self):
        return self._companies

    def lookup(self, name: str | None, *, enabled_only=True):
        company = self._names.get(normalize_company(name)) if self.ready else None
        return company if company and not is_excluded(company.company_id,company.display_name) and (company.enabled or not enabled_only) else None

    def verified_boards(self, source: str):
        return tuple((c, b) for c in self._companies if self.ready and c.enabled and permits_company(c)
                     for b in c.boards if b.source == source and b.enabled and b.verification_status == 'verified')

    def accept(self, job: Job) -> Job | None:
        identity = job.company_identity if job.company_identity is not None else job.company
        company = self.lookup(identity)
        if company is None or (job.company_id and job.company_id != company.company_id):
            return None
        if job.source in ATS_SOURCES and not any(
            c.company_id == company.company_id and b.board_id == job.board_identifier
            for c, b in self.verified_boards(job.source)
        ):
            return None
        return replace(job, company=company.display_name, company_identity=identity,
                       company_id=company.company_id, company_priority=company.effective_priority,
                       company_priority_category=company.priority_category)

    def accept_discovery(self, job: Job) -> Job | None:
        """Open international discovery; India and direct boards retain approval gates."""
        approved = self.accept(job)
        if approved is not None:
            return approved
        identity = job.company_identity if job.company_identity is not None else job.company
        name = normalize_company(identity)
        discovery_id = str(uuid5(NAMESPACE_URL, 'jobbot:company:' + name))
        if (not self.ready or not name or is_excluded(job.company_id, identity)
                or name in self._names or name in self._removed_names
                or job.company_id not in {None, discovery_id}
                or job.source not in {'linkedin','instahyre','remoteok','himalayas','jobicy','weworkremotely'}):
            return None
        from .personal_policy import evaluate_job
        from .models import TargetRegion, MatchClassification
        assessed = evaluate_job(job)
        regions = tuple(r for r in assessed.target_regions if r != TargetRegion.INDIA)
        if not regions or assessed.match_classification == MatchClassification.REJECTED:
            return None
        return replace(assessed, target_regions=regions, company_identity=identity, company_id=discovery_id,
                       company_priority_category='Opportunistic')

    def filter_jobs(self, jobs):
        return [accepted for job in jobs if (accepted := self.accept_discovery(job)) is not None]

    @asynccontextmanager
    async def output(self, jobs):
        async with self._lock:
            yield self.filter_jobs(jobs)

    async def _mutate(self, operation, transform, expected_revision=None):
        async with self._lock:
            if not self.ready:
                raise RegistryError('registry is unavailable')
            if expected_revision is not None and expected_revision != self.revision:
                raise RegistryConflict('registry changed; generate a fresh confirmation')
            companies = validate_records(transform(self._companies))
            if any(not permits_company(c) for c in companies):
                raise RegistryError('A company identity is permanently excluded by owner policy')
            if companies == self._companies:
                return
            removed = {normalize_company(n) for c in self._companies if c.company_id not in {v.company_id for v in companies}
                       for n in (c.display_name, *(a.name for a in c.aliases))}
            revision = await self.backend.save_registry([asdict(c) for c in companies], self.revision, operation)
            self._removed_names.update(removed)
            self._install(revision, companies)

    async def add(self, name, priority, careers_url=''):
        company = replace(new_company(name, priority), pending_careers_url=careers_url)
        def add_if_missing(cs):
            return cs if any(normalize_company(name) in {c.normalized_name, *(normalize_company(a.name) for a in c.aliases)} for c in cs) else (*cs, company)
        await self._mutate('add', add_if_missing)
        return self.lookup(name, enabled_only=False)

    async def remove(self, company_id, *, expected_revision=None):
        await self._change(company_id, 'remove', lambda c: None, expected_revision)

    async def _change(self, company_id, operation, change, expected_revision=None):
        def transform(companies):
            if not any(c.company_id == company_id for c in companies):
                raise RegistryError('unknown company ID')
            return tuple(new for c in companies if (new := change(c) if c.company_id == company_id else c) is not None)
        await self._mutate(operation, transform, expected_revision)

    async def pause(self, company_id):
        await self._change(company_id, 'pause', lambda c: replace(c, enabled=False))

    async def resume(self, company_id):
        await self._change(company_id, 'resume', lambda c: replace(c, enabled=True))

    async def update_priority(self, company_id, priority):
        await self._change(company_id, 'priority', lambda c: replace(c, current_priority=priority,
                                                                   priority_category=priority_category(priority)))

    async def add_alias(self, company_id, name, evidence, verified_at):
        alias = Alias(name, evidence, verified_at)
        await self._change(company_id, 'add_alias', lambda c: replace(c, aliases=(*c.aliases, alias)))

    async def remove_alias(self, company_id, name):
        await self._change(company_id, 'remove_alias', lambda c: replace(c, aliases=tuple(
            a for a in c.aliases if normalize_company(a.name) != normalize_company(name))))

    async def set_board(self, company_id, board: CareerBoard):
        await self._change(company_id, 'set_board', lambda c: replace(c, boards=tuple(
            b for b in c.boards if (b.source, b.board_id.casefold()) != (board.source, board.board_id.casefold())) + (board,)))

    async def remove_board(self, company_id, source, board_id):
        await self._change(company_id, 'remove_board', lambda c: replace(c, boards=tuple(
            b for b in c.boards if (b.source, b.board_id) != (source, board_id))))

    async def import_data(self, records, *, expected_revision=None):
        imported = validate_records(records)
        def merge(companies):
            updates = {c.company_id: c for c in imported}
            return tuple(updates.pop(c.company_id, c) for c in companies) + tuple(updates.values())
        await self._mutate('import', merge, expected_revision)

    def export_data(self):
        return [asdict(c) for c in self._companies]

    def coverage(self):
        statuses = {'pending':'Pending verification','custom_required':'Custom integration required',
                    'general_source_only':'General-source discovery only'}
        result=[]
        for company in self._companies:
            verified=any(board.enabled and board.verification_status=='verified' for board in company.boards)
            if verified:
                status=('VERIFIED_OFFICIAL_EMPTY' if company.coverage_status=='VERIFIED_OFFICIAL_EMPTY' else 'VERIFIED_OFFICIAL') if company.coverage_status.isupper() else 'Verified official integration'
            elif company.coverage_status in {'VERIFIED_OFFICIAL','VERIFIED_OFFICIAL_EMPTY'}:status='IMPLEMENTED_UNVERIFIED'
            else:status=company.coverage_status if company.coverage_status.isupper() else statuses[company.coverage_status]
            result.append(dict(company_id=company.company_id,name=company.display_name,enabled=company.enabled,
                status=status,board_health='Operational health is reported by the polling cache'))
        return result
