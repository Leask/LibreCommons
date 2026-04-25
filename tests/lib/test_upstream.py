import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from lib.upstream import (
    BACKGROUND_PRIORITY,
    FOREGROUND_PRIORITY,
    UpstreamBusyError,
    UpstreamGateSpec,
    acquire_upstream_start_slot,
    delay_upstream_start_slot,
    run_upstream_operation,
)


def test_acquire_upstream_start_slot_background_is_opportunistic(monkeypatch):
    sleep_calls = []

    async def fake_try_acquire(spec):
        del spec
        return False, datetime.now(timezone.utc) + timedelta(seconds=1)

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    monkeypatch.setattr(
        'lib.upstream.try_acquire_upstream_start_slot',
        fake_try_acquire,
    )
    monkeypatch.setattr('lib.upstream.asyncio.sleep', fake_sleep)

    acquired = asyncio.run(
        acquire_upstream_start_slot(
            UpstreamGateSpec('test_background', 0.5),
            priority=BACKGROUND_PRIORITY,
        )
    )

    assert acquired is False
    assert sleep_calls == []


def test_run_upstream_operation_waits_for_foreground_slot(monkeypatch):
    attempts = {'count': 0}
    sleep_calls = []

    async def fake_try_acquire(spec):
        del spec
        attempts['count'] += 1
        if attempts['count'] == 1:
            return False, datetime.now(timezone.utc) + timedelta(seconds=0.25)
        return True, datetime.now(timezone.utc)

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    monkeypatch.setattr(
        'lib.upstream.try_acquire_upstream_start_slot',
        fake_try_acquire,
    )
    monkeypatch.setattr('lib.upstream.asyncio.sleep', fake_sleep)

    result = asyncio.run(
        run_upstream_operation(
            UpstreamGateSpec('test_foreground', 0.5),
            lambda: 'ok',
            priority=FOREGROUND_PRIORITY,
        )
    )

    assert result == 'ok'
    assert attempts['count'] == 2
    assert len(sleep_calls) == 1
    assert sleep_calls[0] >= 0.01


def test_run_upstream_operation_records_upstream_error(monkeypatch):
    noted = []

    async def fake_acquire(spec, *, priority=None):
        del spec, priority
        return True

    async def fake_note(lock_key, exc):
        noted.append((lock_key, str(exc)))

    monkeypatch.setattr(
        'lib.upstream.acquire_upstream_start_slot',
        fake_acquire,
    )
    monkeypatch.setattr('lib.upstream.note_upstream_error', fake_note)

    with pytest.raises(ValueError, match='boom'):
        asyncio.run(
            run_upstream_operation(
                UpstreamGateSpec('test_error', 0.5),
                lambda: (_ for _ in ()).throw(ValueError('boom')),
            )
        )

    assert noted == [('test_error', 'boom')]


def test_run_upstream_operation_raises_busy_for_background(monkeypatch):
    async def fake_acquire(spec, *, priority=None):
        del spec, priority
        return False

    monkeypatch.setattr(
        'lib.upstream.acquire_upstream_start_slot',
        fake_acquire,
    )

    with pytest.raises(UpstreamBusyError, match='test_busy'):
        asyncio.run(
            run_upstream_operation(
                UpstreamGateSpec('test_busy', 0.5),
                lambda: 'never',
                priority=BACKGROUND_PRIORITY,
            )
        )


def test_delay_upstream_start_slot_records_cooldown(monkeypatch):
    calls = []

    async def fake_ensure():
        calls.append(('ensure',))

    async def fake_execute(sql, values, access_mode='primary'):
        calls.append((sql, values, access_mode))

    monkeypatch.setattr('lib.upstream.ensure_upstream_gate_storage', fake_ensure)
    monkeypatch.setattr('lib.upstream.execute', fake_execute)

    asyncio.run(
        delay_upstream_start_slot(
            'pmc_oai',
            120,
            message='too many requests',
        )
    )

    assert calls[0] == ('ensure',)
    assert calls[1][1] == ('pmc_oai', 120.0, 'too many requests')
    assert calls[1][2] == 'primary'
