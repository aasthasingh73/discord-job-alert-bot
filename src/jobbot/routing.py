"""Regional destinations and managed watch specifications; no Discord API calls."""
from .models import TargetRegion


def channel_region(settings, channel_id):
    if settings is None:
        return None
    return next((region for region, target in settings.regional_channels().items() if target == channel_id), None)


def route_jobs(jobs, watch, settings=None):
    if settings is not None and settings.discord_guild_id and watch.guild_id != settings.discord_guild_id:
        return []
    configured = channel_region(settings, watch.channel_id)
    if watch.managed_region and configured != watch.managed_region:
        return []  # Missing/moved configuration cannot send through an old managed destination.
    required = configured or watch.managed_region
    return [job for job in jobs if required is None or required in job.target_regions]


def managed_specs(settings):
    if not settings.discord_guild_id:
        return []
    queries = {'INDIA':('India','onsite+hybrid'), 'LONDON_DUBLIN':('London, Dublin','any'),
               'REMOTE_INDIA':('India','remote')}
    return [dict(guild_id=settings.discord_guild_id,channel_id=channel,role='software engineer',
                 yoe_min=2,yoe_max=6,location=queries[region][0],workplace=queries[region][1],
                 notify_role_id=None,created_by=None,managed_region=region)
            for region,channel in settings.regional_channels().items() if channel]
