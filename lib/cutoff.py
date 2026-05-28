from __future__ import annotations

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo


UTC = timezone.utc
UTC_OFFSET = '+00:00'
ARXIV_SOURCE_TIMEZONE = 'America/New_York'
ARXIV_ANNOUNCEMENT_TIME = time(20, 0)
DATE_ONLY_TIME = time(0, 0)


def utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def normalize_cutoff_date(
    *,
    source_date: str | None,
    source_timezone: str,
    source_time: time,
    now_utc: datetime | None = None,
) -> str | None:
    parsed = parse_iso_date(source_date)
    if not parsed:
        return None

    source_tz = ZoneInfo(source_timezone)
    source_dt = datetime.combine(parsed, source_time, tzinfo=source_tz)
    utc_dt = source_dt.astimezone(UTC)
    now = now_utc.astimezone(UTC) if now_utc else utc_now()
    if utc_dt > now:
        utc_dt = now
    return utc_dt.date().isoformat()


def normalize_knowledge_cutoffs(
    cutoffs: dict[str, str | None],
    *,
    now_utc: datetime | None = None,
) -> dict[str, str | None]:
    strategies = {
        'arxiv_cutoff_date': {
            'key': 'arxiv_cutoff_date',
            'source_timezone': ARXIV_SOURCE_TIMEZONE,
            'source_time': ARXIV_ANNOUNCEMENT_TIME,
        },
        'pubmed_cutoff_date': {
            'key': 'pubmed_cutoff_date',
            'source_timezone': 'UTC',
            'source_time': DATE_ONLY_TIME,
        },
        'policy_ca_cutoff_date': {
            'key': 'policy_ca_cutoff_date',
            'source_timezone': 'UTC',
            'source_time': DATE_ONLY_TIME,
        },
        'policy_tx_cutoff_date': {
            'key': 'policy_tx_cutoff_date',
            'source_timezone': 'UTC',
            'source_time': DATE_ONLY_TIME,
        },
        'policy_wa_cutoff_date': {
            'key': 'policy_wa_cutoff_date',
            'source_timezone': 'UTC',
            'source_time': DATE_ONLY_TIME,
        },
    }
    normalized: dict[str, str | None] = dict(cutoffs)
    for strategy in strategies.values():
        key = strategy['key']
        cutoff = normalize_cutoff_date(
            source_date=cutoffs.get(key),
            source_timezone=strategy['source_timezone'],
            source_time=strategy['source_time'],
            now_utc=now_utc,
        )
        if not cutoff:
            continue
        normalized[key] = cutoff
    normalized['timezone'] = UTC_OFFSET
    return normalized
