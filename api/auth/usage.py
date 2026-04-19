"""Usage tracking and quota enforcement helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Optional, Tuple

from lib.db import get_pool
from lib.schema import table_name

DEFAULT_SEARCH_REQUEST_LIMIT = int(os.getenv('USAGE_DEFAULT_SEARCH_REQUEST_LIMIT', '100'))
DEFAULT_SEARCH_TOKEN_LIMIT = int(os.getenv('USAGE_DEFAULT_SEARCH_TOKEN_LIMIT', '0'))
DEFAULT_A2A_MESSAGE_LIMIT = int(os.getenv('USAGE_DEFAULT_A2A_MESSAGE_LIMIT', '100'))
DEFAULT_A2A_TOKEN_LIMIT = int(os.getenv('USAGE_DEFAULT_A2A_TOKEN_LIMIT', '0'))
USER_USAGE_TABLE = table_name('user_usage')
USER_USAGE_LIMITS_TABLE = table_name('user_usage_limits')


@dataclass(frozen=True)
class UsagePlan:
    search_request_limit: Optional[int]
    search_token_limit: Optional[int]
    a2a_message_limit: Optional[int]
    a2a_token_limit: Optional[int]


@dataclass(frozen=True)
class UsageTotals:
    search_requests: int
    search_tokens: int
    a2a_messages: int
    a2a_tokens: int


@dataclass(frozen=True)
class UsageIncrements:
    search_requests: int = 0
    search_tokens: int = 0
    a2a_messages: int = 0
    a2a_tokens: int = 0

    def __post_init__(self) -> None:
        for field_name, value in (
            ('search_requests', self.search_requests),
            ('search_tokens', self.search_tokens),
            ('a2a_messages', self.a2a_messages),
            ('a2a_tokens', self.a2a_tokens),
        ):
            if value < 0:
                raise ValueError(f'{field_name} must be non-negative')

    def is_noop(self) -> bool:
        return (
            self.search_requests == 0
            and self.search_tokens == 0
            and self.a2a_messages == 0
            and self.a2a_tokens == 0
        )


class UsageLimitExceeded(Exception):
    """Raised when a user exceeds a configured quota."""

    def __init__(self, quota_type: str, limit: Optional[int], attempted_total: int) -> None:
        message = (
            f'Quota exceeded for {quota_type}: current total {attempted_total} exceeds limit {limit}.'
            if limit is not None
            else f'Quota exceeded for {quota_type}.'
        )
        super().__init__(message)
        self.quota_type = quota_type
        self.limit = limit
        self.attempted_total = attempted_total


def _current_period_start(now: Optional[datetime] = None) -> date:
    ts = now or datetime.now(tz=timezone.utc)
    return date(ts.year, ts.month, 1)


async def _get_usage_plan(cur, user_sub: str) -> UsagePlan:
    await cur.execute(
        f"""
        SELECT search_request_limit, search_token_limit, a2a_message_limit, a2a_token_limit
        FROM {USER_USAGE_LIMITS_TABLE}
        WHERE user_sub = %s
        """,
        (user_sub,),
    )
    row = await cur.fetchone()
    if row:
        return UsagePlan(*row)
    return UsagePlan(
        search_request_limit=_coerce_limit(DEFAULT_SEARCH_REQUEST_LIMIT),
        search_token_limit=_coerce_limit(DEFAULT_SEARCH_TOKEN_LIMIT),
        a2a_message_limit=_coerce_limit(DEFAULT_A2A_MESSAGE_LIMIT),
        a2a_token_limit=_coerce_limit(DEFAULT_A2A_TOKEN_LIMIT),
    )


def _coerce_limit(value: int) -> Optional[int]:
    if value <= 0:
        return None
    return value


async def _fetch_usage(cur, user_sub: str, period_start: date) -> UsageTotals:
    await cur.execute(
        f"""
        SELECT search_requests, search_tokens, a2a_messages, a2a_tokens
        FROM {USER_USAGE_TABLE}
        WHERE user_sub = %s AND period_start = %s
        """,
        (user_sub, period_start),
    )
    row = await cur.fetchone()
    if row:
        return UsageTotals(*row)
    return UsageTotals(0, 0, 0, 0)


def _apply_limits(
    plan: UsagePlan,
    totals: UsageTotals,
) -> Tuple[bool, Optional[str], Optional[int], Optional[int]]:
    checks = (
        ('search_requests', plan.search_request_limit, totals.search_requests),
        ('search_tokens', plan.search_token_limit, totals.search_tokens),
        ('a2a_messages', plan.a2a_message_limit, totals.a2a_messages),
        ('a2a_tokens', plan.a2a_token_limit, totals.a2a_tokens),
    )
    for quota_type, limit, observed in checks:
        if limit is not None and observed > limit:
            return True, quota_type, limit, observed
    return False, None, None, None


async def _increment_usage(user_sub: str, increments: UsageIncrements) -> UsageTotals:
    pool = await get_pool()
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            period_start = _current_period_start()
            if increments.is_noop():
                return await _fetch_usage(cur, user_sub, period_start)

            async with conn.transaction():
                plan = await _get_usage_plan(cur, user_sub)
                await cur.execute(
                    f"""
                    INSERT INTO {USER_USAGE_TABLE} AS usage (
                        user_sub,
                        period_start,
                        search_requests,
                        search_tokens,
                        a2a_messages,
                        a2a_tokens
                    )
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (user_sub, period_start) DO UPDATE
                    SET
                        search_requests = usage.search_requests + EXCLUDED.search_requests,
                        search_tokens = usage.search_tokens + EXCLUDED.search_tokens,
                        a2a_messages = usage.a2a_messages + EXCLUDED.a2a_messages,
                        a2a_tokens = usage.a2a_tokens + EXCLUDED.a2a_tokens
                    RETURNING search_requests, search_tokens, a2a_messages, a2a_tokens
                    """,
                    (
                        user_sub,
                        period_start,
                        increments.search_requests,
                        increments.search_tokens,
                        increments.a2a_messages,
                        increments.a2a_tokens,
                    ),
                )
                totals_row = await cur.fetchone()
                totals = UsageTotals(*totals_row)
                exceeded, quota_type, limit, observed = _apply_limits(
                    plan,
                    totals,
                )
                if exceeded:
                    raise UsageLimitExceeded(
                        quota_type or 'usage',
                        limit,
                        observed or 0,
                    )
                return totals


async def record_search_usage(
    user_sub: str,
    *,
    request_count: int = 1,
    token_count: int = 0,
) -> UsageTotals:
    increments = UsageIncrements(
        search_requests=request_count,
        search_tokens=token_count,
    )
    return await _increment_usage(user_sub, increments)


async def record_a2a_usage(
    user_sub: str,
    *,
    message_count: int = 1,
    token_count: int = 0,
) -> UsageTotals:
    increments = UsageIncrements(
        a2a_messages=message_count,
        a2a_tokens=token_count,
    )
    return await _increment_usage(user_sub, increments)


async def record_usage(user_sub: str, increments: UsageIncrements) -> UsageTotals:
    return await _increment_usage(user_sub, increments)


async def get_current_usage(user_sub: str) -> UsageTotals:
    return await _increment_usage(user_sub, UsageIncrements())


__all__ = [
    'UsagePlan',
    'UsageTotals',
    'UsageIncrements',
    'UsageLimitExceeded',
    'record_search_usage',
    'record_a2a_usage',
    'record_usage',
    'get_current_usage',
]
