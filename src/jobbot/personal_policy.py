"""Mandatory personal SDE matching policy shared by every source and output path.

No company approval lives here: JobService applies CompanyRegistry first. Rejected
jobs retain reasons for deterministic offline inspection, but are never published.
"""
from dataclasses import replace
from datetime import datetime, timedelta
import re
import unicodedata
from functools import lru_cache

from .experience import ExperienceEvidence, extract_experience
from .models import Job, JobLocation, MatchClassification as Match, SearchQuery, TargetRegion as Region
from .compensation import assess_compensation,RANK as COMPENSATION_RANK


def normalized(text):
    return ' '.join(unicodedata.normalize('NFKC', text or '').casefold().replace('–','-').replace('—','-').split())


def _has(pattern, text):
    return bool(re.search(pattern, text, re.I))


_BACKEND_WORK = r'(?:build|design|develop|implement|own|engineer|maintain)\w*\s+(?:\w+[ ,/-]+){0,7}(?:back.end|server.side|apis?\b|distributed systems|software services|infrastructure software|platform software|microservices)'
_ROLE_EXCLUSIONS = r'\b(?:intern(?:ship)?|new.grad(?:uate)?|graduate (?:program|engineer|software)|fresher|apprentice(?:ship)?|engineering manager|engineer(?:ing)? director|director|principal|distinguished|architect|sdet|qa|quality assurance|test automation|test engineer|technical support|customer support|solutions? consultant|sales engineer|business analyst|data analyst|research scientist)\b'


def role_suitability(job: Job):
    return _role_suitability(job.title,job.description)


@lru_cache(maxsize=256)
def _role_suitability(raw_title,description):
    title = normalized(raw_title)
    text = normalized(description)
    mts = _has(r'\b(?:member of (?:the )?technical staff|mts)\b', title)
    if _has(_ROLE_EXCLUSIONS, title) or (not mts and _has(r'\bstaff\b', title)):
        return None, False, 'Mandatory title exclusion.'
    if _has(r'\b(?:manager|head of|vice president|vp)\b', title):
        return None, False, 'Management role excluded.'
    backend = _has(_BACKEND_WORK, text)
    if _has(r'\b(?:data engineer|analytics engineer|machine learning researcher)\b', title):
        return None, False, 'Unrelated data or research role.'
    if _has(r'(?:primarily|exclusively|only|primary (?:focus|responsibility))\s+(?:\w+\s+){0,5}(?:front[ -]?end|mobile|manual operations|manual (?:deployment|server)|support tickets|data pipelines|research science|test automation|quality assurance)', text):
        return None, False, 'Published primary responsibilities are outside backend software engineering.'
    if _has(r'you will (?:provide|deliver|handle) (?:technical|customer) support', text):
        return None, False, 'Responsibilities describe a support role.'
    if _has(r'(?:people management|direct reports|performance reviews|hiring and managing|manage|supervise|hire|performance reviews? for)\s+(?:a |the )?(?:team|engineers|direct reports)', text) and _has(r'\blead\b', title):
        return None, False, 'Technical lead has explicit management responsibilities.'
    if _has(r'\blead\b', title) and _has(r'people management|direct reports|performance reviews', text):
        return None, False, 'Technical lead has explicit people-management duties.'
    if _has(r'front[ -]?end|mobile|\bios\b|android', title) and not backend:
        return None, False, 'Frontend-only or mobile-only role.'
    if _has(r'full[ -]?stack', title):
        if not backend:
            return None, True, 'Full-stack role lacks clear substantial backend responsibilities.'
        return 'backend', False, 'Full-stack role has explicit backend engineering responsibilities.'
    if _has(r'\b(?:platform|infrastructure|reliability|sre|devops)\b', title):
        if _has(r'\b(?:sre|devops)\b', title) and not backend:
            return None, False, 'Pure operations role lacks published software engineering scope.'
        if _has(r'(?:manual operations|manual deployments?|ticket handling|server administration|rotating passwords)', text) and not backend:
            return None, False, 'Infrastructure role is primarily manual operations.'
        return 'platform', not backend, 'Platform/infrastructure software scope confirmed.' if backend else 'Software scope of platform/infrastructure role needs review.'
    supported = mts or _has(r'\b(?:software (?:development )?(?:engineer|developer)|sde|swe|back[ -]?end (?:software )?(?:engineer|developer)|distributed systems engineer|systems software engineer)\b', title)
    if not supported:
        return None, False, 'Title is outside supported software engineering families.'
    category = 'backend' if _has(r'back[ -]?end', title) else 'systems' if 'systems' in title else 'software'
    uncertain = _has(r'\blead\b', title) or (_has(r'front[ -]?end|mobile|\bios\b|android', title) and backend)
    return category, uncertain, 'Relevant individual-contributor software engineering role.'


def published_experience(job: Job):
    return _published_experience(job.title,job.description,job.required_qualifications,
                                 job.preferred_qualifications,job.yoe_min,job.yoe_max)


@lru_cache(maxsize=256)
def _published_experience(title,description,required,preferred,low,high):
    evidence = extract_experience(title + '\n' + description,required=required,preferred=preferred)
    # Adapter fields are explicit numeric source requirements; seniority labels never fill them.
    if low is not None or high is not None:
        if low is not None and (low < 0 or high is not None and high < low):
            return ExperienceEvidence(kind='conflicting', reasons=('Invalid structured experience bounds.',))
        if evidence.kind == 'explicit_text':
            if (low, high) != (evidence.minimum, evidence.maximum):
                return replace(evidence, kind='conflicting', reasons=(
                    'Structured and textual overall requirements disagree; textual requirements retained for mandatory bounds.',))
            return evidence
        if evidence.kind == 'conflicting':
            return evidence
        return ExperienceEvidence(low, high, 'explicit_structured', ('Published structured overall experience requirement.',))
    return evidence


def classify_experience(evidence):
    low, high = evidence.minimum, evidence.maximum
    if low is not None and low > 6:
        return Match.REJECTED, 'Mandatory published minimum exceeds six years.'
    if high is not None and high < 2:
        return Match.REJECTED, 'Published maximum is below two years.'
    if evidence.kind in {'missing', 'preferred_only', 'conflicting'}:
        return Match.NEEDS_REVIEW, evidence.reasons[0]
    if low is None:
        return Match.NEEDS_REVIEW, 'Overall minimum experience is unspecified.'
    if low >= 5:
        return Match.STRETCH_MATCH, 'Published minimum of five to six years is a stretch.'
    if 3 <= low <= 4:
        return Match.HIGH_MATCH, 'Published requirement aligns with three to four years of experience.'
    return Match.GOOD_MATCH, 'Published requirements overlap the broader two-to-six-year target.'


_COUNTRIES = {'in':'IN','ind':'IN','india':'IN','bharat':'IN','gb':'GB','gbr':'GB','uk':'GB','united kingdom':'GB','england':'GB',
              'ie':'IE','irl':'IE','ireland':'IE','us':'US','usa':'US','united states':'US','ca':'CA','canada':'CA'}
_FOREIGN = r'\b(?:united states|usa|u\.s\.|us|canada|ontario|pakistan|australia|germany|singapore|united kingdom|uk|ireland|texas|ohio|california|new hampshire)\b'


def country_code(value):
    return _COUNTRIES.get(normalized(value), normalized(value).upper())


def workplace_mode(job):
    context = normalized(job.title + ' ' + job.location)
    description = normalized(job.description)
    # Hybrid wins over a generic remote flag or a source marketed as remote-only.
    if any(loc.work_mode == 'hybrid' for loc in job.structured_locations) or job.work_mode == 'hybrid' or _has(r'\bhybrid\b', context) or _has(r'\bhybrid (?:role|position|working)|\d days (?:a week )?in (?:the )?office', description):
        return 'hybrid'
    if any(loc.work_mode == 'onsite' for loc in job.structured_locations) or job.work_mode == 'onsite' or _has(r'\bon[ -]?site (?:role|position)\b', description):
        return 'onsite'
    if job.work_mode == 'remote' or job.remote is True or _has(r'\bremote\b|work.from.home', context):
        return 'remote'
    return None


def regional_evidence(job):
    from .filters import INDIA_CITIES, INDIA_STATES
    india_names = (*INDIA_CITIES, *INDIA_STATES, 'blr', 'india', 'bharat')
    cities = r'\b(?:' + '|'.join(re.escape(c) for c in india_names) + r')\b'
    location_text = re.sub(r'(india|ireland|united kingdom|uk)\s*,\s*(?=(?:london|dublin|bengaluru|bangalore|hyderabad|pune)\b)', r'\1;', job.location, flags=re.I)
    locations = job.structured_locations or tuple(JobLocation(s.strip()) for s in re.split(r';|\n|\s/\s|\bor\b', location_text, flags=re.I) if s.strip())
    india = london_dublin = False
    locations = tuple(JobLocation(part.strip(), loc.country_code, loc.work_mode) for loc in locations for part in loc.name.split(';') if part.strip() or loc.country_code)
    for location in locations:
        text = normalized(location.name)
        code = country_code(location.country_code)
        explicit_india = _has(r'\bindia\b|\bbharat\b', text) or code == 'IN'
        foreign = (bool(code) and code != 'IN') or _has(_FOREIGN, text)
        if not code and ',' in text:
            tail = text.rsplit(',', 1)[-1].strip()
            recognized_tail = country_code(tail) == 'IN' or _has(cities, tail) or _has(r'^(?:remote|hybrid|on[ -]?site)$', tail)
            # An unknown suffix cannot silently be treated as an Indian state/country.
            foreign = foreign or not recognized_tail
        if (explicit_india or _has(cities, text)) and not foreign:
            india = True
        london = _has(r'\b(?:london|greater london|city of london)\b', text)
        dublin = _has(r'\bdublin\b', text)
        uk = code == 'GB' or not code and _has(r'\b(?:uk|united kingdom|great britain|england|gb)\b', text)
        ireland = code == 'IE' or not code and _has(r'\b(?:ireland|ie)\b', text)
        wrong_city = _has(r'\b(?:ontario|canada|texas|ohio|california|usa|united states|us)\b', text)
        if not wrong_city and ((london and uk) or (dublin and ireland)):
            london_dublin = True
    return india, london_dublin


def remote_eligibility(job):
    if workplace_mode(job) != 'remote':
        return 'Not fully remote', ('Hybrid, onsite or unknown workplace mode cannot qualify for REMOTE_INDIA.',)
    location = normalized(job.location + ' ' + ' '.join(loc.name for loc in job.structured_locations))
    text = normalized(job.description + ' ' + job.required_qualifications)
    eligible = {country_code(c) for c in job.eligible_countries}
    excluded = {country_code(c) for c in job.excluded_countries}
    india_excluded = 'IN' in excluded or _has(r'(?:excluding|except|not (?:available|eligible|open) (?:in|to)|cannot hire in)\s+india|india\s+(?:is )?(?:excluded|not eligible)', location + ' ' + text)
    restricted_other = _has(r'\b(?:us|usa|united states|europe|eu|uk|united kingdom|canada)[ -]only\b|\b(?:us|usa|europe|eu|uk) remote\b|remote\s*[-:,]\s*(?:us|usa|europe|uk)\b', location + ' ' + text)
    restricted_other |= bool({country_code(loc.country_code) for loc in job.structured_locations if loc.country_code} - {'IN'}) and not ('IN' in eligible or any(country_code(loc.country_code)=='IN' for loc in job.structured_locations))
    restricted_other |= bool(_has(r'\b(?:united states|usa|us|united kingdom|uk|ireland|canada|europe|european union|eu|australia|germany|france|netherlands|spain|portugal|poland|singapore|new zealand|emea|latin america|latam)\b', location)
                             and not _has(r'\bindia\b|\bworldwide\b|anywhere in the world', location)
                             and 'IN' not in eligible)
    restricted_other |= _has(r'(?:must (?:be|reside)|candidates? must be)\s+(?:based |located |resident )?in (?:the )?(?:us|usa|united states|europe|uk|canada)\b', text)
    if india_excluded or restricted_other or (eligible and 'IN' not in eligible):
        return 'India excluded', ('Published geographical restrictions exclude or do not include India.',)
    explicit_india = _has(r'\bindia\b', location) or 'IN' in eligible or any(country_code(loc.country_code) == 'IN' for loc in job.structured_locations)
    explicit_india |= _has(r'(?:remote (?:role )?(?:in|from)|(?:open|available) to candidates (?:in|from)|candidates? (?:must )?(?:be )?(?:based|located|reside) in|must reside in|(?:hire|hiring) (?:candidates )?in|eligible countries\s*:)\s*india\b', text)
    worldwide = job.worldwide_eligible is True or _has(r'\bworldwide\b|anywhere in the world|all countries', location)
    worldwide |= _has(r'(?:hire|hiring|eligible|work remotely)\s+(?:from |in )?(?:worldwide|anywhere in the world|all countries)', text)
    if explicit_india or worldwide:
        return 'India eligible', ('Explicit India eligibility.' if explicit_india else 'Explicit worldwide eligibility with no India exclusion.',)
    return 'Unverified', ('Fully remote, but India hiring eligibility is unverified.',)


def employment_classification(job):
    if job.employment_classification in {'Contractor','Employee'}:return job.employment_classification
    text = normalized(job.title+' '+job.description)
    if _has(r'\b(?:independent contractor|contractor|b2b contract|contract engagement|contract position)\b',text):
        return 'Contractor'
    if _has(r'\b(?:full.time|permanent employee|employment contract|employee role)\b',text):
        return 'Employee'
    return 'Not disclosed'


def remote_classification(job):
    status, _ = remote_eligibility(job)
    if workplace_mode(job) != 'remote':
        return 'Not fully remote'
    text = normalized(job.location+' '+job.description+' '+job.required_qualifications)
    if status == 'India eligible':
        if employment_classification(job) == 'Contractor':
            return 'International contractor accessible from India'
        if job.worldwide_eligible is True or _has(r'\bworldwide\b|anywhere in the world|all countries',job.location) or 'worldwide' in ' '.join(remote_eligibility(job)[1]).lower():
            return 'Worldwide remote'
        return 'India-eligible remote'
    eligible = {country_code(c) for c in job.eligible_countries}
    for pattern, code, label in [(r'\b(?:us|usa|united states)\b','US','US-only remote'),
                                 (r'\b(?:uk|united kingdom)\b','GB','UK-only remote'),
                                 (r'\b(?:ireland)\b','IE','Ireland-only remote')]:
        if eligible == {code} or _has(pattern,job.location) and status != 'India eligible':
            return label
    if status == 'India excluded':
        return 'Other geographically restricted remote'
    return 'Unverified remote geography'


def sponsorship(job):
    text = normalized(job.description + ' ' + job.required_qualifications)
    unavailable = _has(r"(?:no|without|(?:cannot|can't|unable to|do not|don't|not able to) (?:provide|offer))\s+(?:visa )?sponsorship|sponsorship (?:is )?(?:not available|unavailable|not (?:provided|offered))", text)
    available = _has(r'(?:visa )?sponsorship (?:is )?(?:available|provided|offered)|(?:provide|offer) (?:visa )?sponsorship', text)
    authorization = _has(r'(?:must|require|requires|required).{0,45}(?:existing|current|valid|unrestricted|right to work|authorized to work)|(?:existing|current) work authori[sz]ation.{0,20}required', text)
    status = 'Sponsorship explicitly unavailable' if unavailable else 'Sponsorship explicitly available' if available else job.sponsorship_status
    return status, 'Existing work authorization required' if authorization else job.work_authorization_requirement


def assign_regions(job):
    india, london = regional_evidence(job)
    mode = workplace_mode(job)
    remote_status, evidence = remote_eligibility(job)
    regions = []
    if mode != 'remote':
        if india: regions.append(Region.INDIA)
        if london: regions.append(Region.LONDON_DUBLIN)
    elif remote_status == 'India eligible':
        regions.append(Region.REMOTE_INDIA)
    if london and Region.LONDON_DUBLIN not in regions:
        regions.append(Region.LONDON_DUBLIN)
    return tuple(regions), remote_status, evidence


def query_role_matches(job, query):
    from .filters import tokenize
    title = set(tokenize(job.title))
    for role in query.roles:
        tokens = set(tokenize(role))
        if tokens <= {'software','engineer'} and tokens:
            return True  # Mandatory personal role policy has already checked suitability.
        if tokens and tokens <= title:
            return True
    return False


def query_location_matches(job, query):
    from .filters import _alias_regex
    mode = workplace_mode(job)
    if mode == 'remote':
        # A remote watch for India still requires independent confirmed hiring eligibility.
        india_watch = remote_eligibility(job)[0] == 'India eligible' and any(
            normalized(loc) in {'india','bharat','remote','remote_india','worldwide'} for loc in query.locations)
        london_watch = regional_evidence(job)[1] and any(_has(r'\b(?:london|dublin|uk|united kingdom|ireland|gb|ie)\b', loc) for loc in query.locations) and bool(_alias_regex(query.locations).search(job.location.lower()))
        return 'remote' in query.workplaces and (india_watch or london_watch)
    if mode is None:
        if not {'onsite','hybrid'} & set(query.workplaces): return False
    elif mode not in query.workplaces:
        return False
    # Regional policy prevents same-named foreign cities from passing this narrowing step.
    names = job.location + ' ' + ' '.join(loc.name + ' ' + ('India' if country_code(loc.country_code)=='IN' else '') for loc in job.structured_locations)
    return bool(_alias_regex(query.locations).search(names.lower()))


def evaluate_job(job: Job, query: SearchQuery | None = None, *, now: datetime | None = None, window: timedelta | None = None) -> Job:
    job=assess_compensation(job)
    category, uncertain_role, role_reason = role_suitability(job)
    experience = published_experience(job)
    classification, experience_reason = classify_experience(experience)
    regions, remote_status, geo = assign_regions(job)
    sponsor, authorization = sponsorship(job)
    reasons = [role_reason, experience_reason]
    if category is None or not regions:
        classification = Match.REJECTED
        if not regions: reasons.extend(geo if workplace_mode(job)=='remote' else ('No verified target location (India, London UK or Dublin Ireland).',))
    elif classification != Match.REJECTED and uncertain_role:
        classification = Match.NEEDS_REVIEW
    if query is not None:
        if not query_role_matches(job, query):
            classification = Match.REJECTED; reasons.append('Excluded by narrower requested role.')
        if not query_location_matches(job, query):
            classification = Match.REJECTED; reasons.append('Excluded by narrower requested location/workplace.')
        if not (experience.minimum is None and experience.maximum is None):
            if (experience.minimum is not None and experience.minimum > query.yoe_max) or (experience.maximum is not None and experience.maximum < query.yoe_min):
                classification = Match.REJECTED; reasons.append('Published experience does not overlap the narrower requested range.')
    if now is not None and window is not None and job.posted_at is not None and job.posted_at < now-window:
        classification = Match.REJECTED; reasons.append('Published posting date is outside the search window.')
    return replace(job, match_classification=classification, match_reasons=tuple(dict.fromkeys(reasons)),
                   target_regions=regions, role_category=category, role_needs_review=uncertain_role,
                   published_experience_min=experience.minimum, published_experience_max=experience.maximum,
                   experience_evidence_type=experience.kind, remote_eligibility_status=remote_status,
                   geographical_evidence=tuple(dict.fromkeys((*job.geographical_evidence, *geo))),
                   remote_classification=remote_classification(job), employment_classification=employment_classification(job),
                   relocation_status='Relocation support published' if _has(r'(?:offer|provide|available|support).{0,30}relocation|relocation (?:support|assistance|package)',normalized(job.description)) else 'Not disclosed',
                   sponsorship_status=sponsor, work_authorization_requirement=authorization)


def ranking_key(job):
    classes = {Match.HIGH_MATCH:0, Match.GOOD_MATCH:1, Match.STRETCH_MATCH:2, Match.NEEDS_REVIEW:3, Match.REJECTED:4}
    priorities = {'Tier 1':0,'Tier 2':1,'Watch':2,'Opportunistic':3,'Secondary':4}
    role_rank = 1 if job.role_needs_review else 0
    bangalore = Region.INDIA in job.target_regions and _has(r'\b(?:bengaluru|bangalore|blr)\b', job.location + ' ' + ' '.join(l.name for l in job.structured_locations))
    return (role_rank, classes.get(job.match_classification,3),COMPENSATION_RANK.get(job.compensation_preference,3), priorities.get(job.company_priority_category,5),
            0 if bangalore else 1, job.posted_at is None,
            -job.posted_at.timestamp() if job.posted_at else 0,
            normalized(job.company), normalized(job.title), normalized(job.location), job.source, job.job_id)


def retain_candidate(job):
    """Bound description retention to mandatory policy candidates across all watches.

    Provider pagination/health still completes. Rejected catalogue entries need no cache.
    Detail-dependent cards retain their existing enrichment path.
    """
    category, uncertain, _ = role_suitability(job)
    if category is None and not uncertain:
        return False
    return evaluate_job(job).match_classification != Match.REJECTED or (
        job.needs_detail and (category is not None or uncertain)
        and classify_experience(published_experience(job))[0] != Match.REJECTED)


def cache_candidate(job):
    """Keep rejected observations for eligibility changes, with compact policy proof."""
    if retain_candidate(job) or len(job.description)+len(job.required_qualifications)+len(job.preferred_qualifications)<=2400:
        return job
    from .job_history import compact_job, restore_job
    return restore_job(compact_job(job))
