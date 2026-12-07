from __future__ import annotations

import os
from dataclasses import dataclass, field
from .gmail_config import GmailConfig

DEFAULT_SOURCES = (
    "linkedin,instahyre,remoteok,himalayas,jobicy,weworkremotely,ashby,greenhouse,lever,smartrecruiters"
)


def _load_dotenv(path: str = ".env") -> None:
    """Minimal .env reader so local runs work without extra dependencies.
    Real environment variables always win."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        raise SystemExit(f"{name} must be a whole number, got {raw!r}") from None


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        raise SystemExit(f"{name} must be a number, got {raw!r}") from None


def _discord_id(name):
    value = os.environ.get(name, '').strip()
    if not value:
        return None
    if not value.isdigit() or not 0 < int(value) < 2**64:
        raise SystemExit(f'{name} must be a positive Discord ID')
    return int(value)


@dataclass(frozen=True)
class Settings:
    discord_token: str
    database_url: str | None = None
    sync_commands: bool = False
    dev_guild_id: int | None = None
    target_companies_file: str = "target_companies.json"
    allow_memory_backend: bool = False
    companies_file: str = "companies.json"
    poll_interval_minutes: int = 60
    http_min_delay: float = 2.0
    enabled_sources: list[str] = field(default_factory=list)
    port: int = 8080
    log_level: str = "INFO"
    discord_guild_id: int | None = None
    discord_india_channel_id: int | None = None
    discord_london_dublin_channel_id: int | None = None
    discord_remote_channel_id: int | None = None
    discord_control_channel_id: int | None = None
    discord_status_channel_id: int | None = None
    discord_admin_user_ids: tuple[int, ...] = ()
    source_poll_intervals: dict[str, int] = field(default_factory=dict)
    gmail: GmailConfig = field(default_factory=GmailConfig)

    def regional_channels(self):
        return {'INDIA': self.discord_india_channel_id,
                'LONDON_DUBLIN': self.discord_london_dublin_channel_id,
                'REMOTE_INDIA': self.discord_remote_channel_id}

    def missing_regional_config(self):
        names = ['DISCORD_GUILD_ID'] if not self.discord_guild_id else []
        names += ['DISCORD_' + key + '_CHANNEL_ID' for key, value in
                  [('INDIA',self.discord_india_channel_id),('LONDON_DUBLIN',self.discord_london_dublin_channel_id),
                   ('REMOTE',self.discord_remote_channel_id)] if not value]
        return names

    def validate_routing(self):
        channels = [value for value in self.regional_channels().values() if value is not None]
        if len(channels) != len(set(channels)):
            raise SystemExit('Regional channel IDs must be distinct')
        if any(value in channels for value in (self.discord_control_channel_id,self.discord_status_channel_id) if value):
            raise SystemExit('Control/status channels must be separate from regional job channels')
        if not self.allow_memory_backend and self.missing_regional_config():
            raise SystemExit('Missing required regional configuration: ' + ', '.join(self.missing_regional_config()))


    @classmethod
    def from_env(cls) -> "Settings":
        _load_dotenv()
        token = os.environ.get("DISCORD_TOKEN", "").strip()
        if not token:
            raise SystemExit("DISCORD_TOKEN is missing. Copy .env.example to .env and fill it in.")
        guild = os.environ.get("DEV_GUILD_ID", "").strip()
        sources = os.environ.get("ENABLED_SOURCES", DEFAULT_SOURCES)
        admin_raw = os.environ.get('DISCORD_ADMIN_USER_IDS', '').strip()
        ids = admin_raw.split(',') if admin_raw else []
        if any(not v.strip().isdigit() or not 0 < int(v.strip()) < 2**64 for v in ids):
            raise SystemExit('DISCORD_ADMIN_USER_IDS must contain comma-separated positive Discord IDs')
        intervals={}
        for entry in os.environ.get('SOURCE_POLL_INTERVAL_MINUTES','').split(','):
            if not entry.strip():continue
            try:
                name,minutes=entry.strip().split(':')
                if name not in (DEFAULT_SOURCES+',gmail_naukri,gmail_cutshort').split(',') or not 1<=int(minutes)<=10080:raise ValueError
                if name.startswith('gmail_') and not 60<=int(minutes)<=180:raise ValueError
                intervals[name]=int(minutes)
            except ValueError:
                raise SystemExit('SOURCE_POLL_INTERVAL_MINUTES must use known_source:positive_minutes entries') from None
        settings = cls(
            discord_token=token,
            database_url=os.environ.get("DATABASE_URL", "").strip() or None,
            sync_commands=os.environ.get("SYNC_COMMANDS", "0").strip() in {"1", "true", "yes"},
            dev_guild_id=int(guild) if guild.isdigit() else None,
            target_companies_file=os.environ.get("TARGET_COMPANIES_FILE", "target_companies.json").strip(),
            allow_memory_backend=os.environ.get("ALLOW_MEMORY_BACKEND", "0").strip() == "1",
            companies_file=os.environ.get("COMPANIES_FILE", "companies.json").strip(),
            poll_interval_minutes=max(15, _int("POLL_INTERVAL_MINUTES", 60)),
            http_min_delay=max(0.5, _float("HTTP_MIN_DELAY_SECONDS", 2.0)),
            enabled_sources=[s.strip().lower() for s in sources.split(",") if s.strip()],
            port=_int("PORT", 8080),
            log_level=os.environ.get("LOG_LEVEL", "INFO").strip().upper(),
            source_poll_intervals=intervals,
            gmail=GmailConfig.from_env(),
            discord_guild_id=_discord_id('DISCORD_GUILD_ID'),
            discord_india_channel_id=_discord_id('DISCORD_INDIA_CHANNEL_ID'),
            discord_london_dublin_channel_id=_discord_id('DISCORD_LONDON_DUBLIN_CHANNEL_ID'),
            discord_remote_channel_id=_discord_id('DISCORD_REMOTE_CHANNEL_ID'),
            discord_control_channel_id=_discord_id('DISCORD_CONTROL_CHANNEL_ID'),
            discord_status_channel_id=_discord_id('DISCORD_STATUS_CHANNEL_ID'),
            discord_admin_user_ids=tuple(dict.fromkeys(int(v.strip()) for v in ids)),
        )

        settings.validate_routing()
        return settings
