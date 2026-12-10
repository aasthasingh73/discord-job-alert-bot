from __future__ import annotations

from datetime import datetime
from typing import Iterator, Sequence

import discord

from .filters import job_experience
from .personal_policy import workplace_mode
from .models import Job, SearchQuery, MatchClassification
from .discord_safety import safe_text, safe_url
from .util import truncate
from .compensation import compensation_text

SOURCE_COLORS = {
    "linkedin": 0x0A66C2,
    "instahyre": 0x2B6CB0,
    "remoteok": 0xEF4B4B,
    "himalayas": 0x1F8A70,
    "jobicy": 0xF39C12,
    "weworkremotely": 0x1D6A8E,
    "ashby": 0x6C5CE7,
    "greenhouse": 0x24A47F,
    "lever": 0x2D3436,
}
EMBEDS_PER_MESSAGE = 10


def experience_text(job: Job) -> str | None:
    """Only experience that the listing states; guesses from the title are not shown."""
    low, high = job_experience(job)
    if low is None:
        return None
    if high is None:
        return f"{low:g}+ yrs"
    if high == low:
        return f"{low:g} yrs"
    return f"{low:g}-{high:g} yrs"


_MODE_LABELS = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "On-site"}


MATCH_COLORS = {'HIGH_MATCH':0x2ECC71, 'GOOD_MATCH':0x3498DB,
                'STRETCH_MATCH':0xE67E22, 'NEEDS_REVIEW':0xF1C40F}


def job_embed(job: Job) -> discord.Embed:
    if job.match_classification == MatchClassification.REJECTED:
        raise ValueError('Rejected jobs cannot be published')
    official = safe_url(job.official_application_url) if job.official_application_verified else None
    listing = safe_url(job.url)
    link = official or listing
    experience = experience_text(job)
    facts = experience or 'Experience: Not published — review required'
    mode = _MODE_LABELS.get(workplace_mode(job) or '', 'Workplace unknown')
    lines = [f'**{safe_text(job.company,80)}** · {safe_text(job.location,160) or "Location unknown"}',
             safe_text(facts + ' · ' + mode,250)]
    if job.match_classification:
        lines.append(job.match_classification.value + ' · ' + ', '.join(job.target_regions))
        lines.append(safe_text(' '.join(job.match_reasons),400))
    embed = discord.Embed(title=safe_text(job.title,200),url=link,description='\n'.join(lines),
                          color=MATCH_COLORS.get(job.match_classification,SOURCE_COLORS.get(job.source,0x5865F2)))
    if job.notification_label:
        embed.add_field(name='Discovery status',value=safe_text(job.notification_label,200),inline=False)
    embed.add_field(name='Priority',value=safe_text(job.company_priority or job.company_priority_category or 'Unknown',200))
    embed.add_field(name='Experience',value=safe_text(experience or 'Not published — review required',200))
    job_id = job.job_id if job.job_id and not job.job_id.startswith(('http://','https://')) else 'Not published'
    embed.add_field(name='Source / Job ID',value=safe_text(job.source_label,80)+' / '+safe_text(job_id,120))
    date = f'<t:{int(job.posted_at.timestamp())}:R>' if job.posted_at else 'Not published'
    embed.add_field(name='Posting time (source estimate)' if job.posting_date_evidence=='relative' else 'Published posting date',value=date)
    if link:
        embed.add_field(name='Verified official application' if official else 'Listing link',value=link,inline=False)
    else:
        embed.add_field(name='Listing link',value='Unavailable or unsafe URL',inline=False)
    if any(r in job.target_regions for r in ('LONDON_DUBLIN','REMOTE_INDIA')):
        embed.add_field(name='Engagement / Relocation',value=safe_text(job.employment_classification+' · '+job.relocation_status,250),inline=False)
    if 'LONDON_DUBLIN' in job.target_regions:
        embed.add_field(name='Sponsorship / Work authorization',value=safe_text(job.sponsorship_status+' · '+job.work_authorization_requirement,600),inline=False)
    if 'REMOTE_INDIA' in job.target_regions:
        embed.add_field(name='India remote eligibility',value=safe_text(job.remote_classification+' · '+job.remote_eligibility_status+' · '+' '.join(job.geographical_evidence),800),inline=False)
    if job.source in {'himalayas','jobicy'}:
        embed.add_field(name='Source',value='https://himalayas.app' if job.source=='himalayas' else 'https://jobicy.com',inline=False)
    embed.set_footer(text=safe_text(f'via {job.source_label}',120))
    if job.salary_text:
        embed.add_field(name='Salary (as published)',value=safe_text(job.salary_text,200),inline=False)
    embed.add_field(name='Compensation evidence',value=safe_text(compensation_text(job),350),inline=False)
    return embed


def chunk_embeds(embeds: Sequence[discord.Embed]) -> Iterator[list[discord.Embed]]:
    group = []
    length = 0
    for embed in embeds:
        if group and (len(group) >= EMBEDS_PER_MESSAGE or length + len(embed) > 6000):
            yield group
            group, length = [], 0
        group.append(embed)
        length += len(embed)
    if group:
        yield group


def watch_summary(query: SearchQuery) -> str:
    return query.describe()


def posted_since_text(now: datetime, since_label: str) -> str:
    return f"in the last {since_label}"
