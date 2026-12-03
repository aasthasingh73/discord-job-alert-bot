from __future__ import annotations

import html as html_lib
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_BLOCK_TAG_RE = re.compile(r"</?(?:p|br|li|ul|ol|div|h[1-6]|tr)[^>]*>", re.IGNORECASE)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def strip_html(raw: str | None) -> str:
    """Cheap HTML to text. Good enough for scanning descriptions for 'N years'."""
    if not raw:
        return ""
    text = html_lib.unescape(raw)
    # Some feeds (Greenhouse) double-escape the markup.
    if "&lt;" in text:
        text = html_lib.unescape(text)
    text = _BLOCK_TAG_RE.sub(" ", text)
    text = _TAG_RE.sub(" ", text)
    return _WS_RE.sub(" ", html_lib.unescape(text)).strip()


def clean(text: str | None) -> str:
    return _WS_RE.sub(" ", html_lib.unescape(text or "")).strip()


def parse_datetime(value: object) -> datetime | None:
    """ISO 8601, RFC 822, epoch seconds or epoch milliseconds -> aware UTC datetime."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
            number = float(value)
            if number > 1e11:  # milliseconds
                number /= 1000.0
            return datetime.fromtimestamp(number, tz=timezone.utc)
        text = str(value).strip()
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


_RELATIVE_RE = re.compile(
    r"(\d+)\s*(second|minute|hour|day|week|month|year)s?\s+ago", re.IGNORECASE
)
_UNIT_SECONDS = {
    "second": 1,
    "minute": 60,
    "hour": 3600,
    "day": 86400,
    "week": 7 * 86400,
    "month": 30 * 86400,
    "year": 365 * 86400,
}


def parse_relative_time(text: str | None, now: datetime) -> datetime | None:
    """'20 hours ago' -> now - 20h. 'just now' -> now. Anything else -> None."""
    if not text:
        return None
    lowered = text.strip().lower()
    if "just now" in lowered or lowered in {"now", "today"}:
        return now
    match = _RELATIVE_RE.search(lowered)
    if not match:
        return None
    seconds = int(match.group(1)) * _UNIT_SECONDS[match.group(2).lower()]
    return now - timedelta(seconds=seconds)


def parse_since(text: str) -> timedelta | None:
    """'90m', '6h', '2d' -> timedelta. None when the text is not a valid window."""
    match = re.fullmatch(r"\s*(\d{1,4})\s*([mhd])\s*", (text or "").lower())
    if not match:
        return None
    value, unit = int(match.group(1)), match.group(2)
    if value <= 0:
        return None
    return timedelta(minutes=value) if unit == "m" else (
        timedelta(hours=value) if unit == "h" else timedelta(days=value)
    )


def format_age(posted: datetime, now: datetime) -> str:
    seconds = max(0, int((now - posted).total_seconds()))
    if seconds < 3600:
        return f"{max(1, seconds // 60)}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def truncate(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
