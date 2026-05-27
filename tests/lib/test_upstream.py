import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from lib.upstream import (
    BACKGROUND_PRIORITY,
    FOREGROUND_PRIORITY,
    UpstreamBusyError,
    UpstreamGateSpec,
    _reset_upstream_egress_identity_for_tests,
    acquire_upstream_start_slot,
    delay_upstream_start_slot,
    initialize_upstream_egress_identity,
    run_upstream_operation,
    try_acquire_upstream_start_slot,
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

    async def fake_note(lock_key, exc, **_kwargs):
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
    _reset_upstream_egress_identity_for_tests()
    monkeypatch.setenv('UPSTREAM_LIMIT_SCOPE', 'global')
    monkeypatch.setenv('UPSTREAM_OWNER_ID', 'test-owner')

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
    assert calls[1][1] == (
        'pmc_oai',
        120.0,
        'too many requests',
        'test-owner',
    )
    assert calls[1][2] == 'primary'


def test_upstream_gate_scopes_public_ip_limited_keys(monkeypatch):
    calls = []
    _reset_upstream_egress_identity_for_tests()
    monkeypatch.setenv('UPSTREAM_EGRESS_ID', '203.0.113.10')
    monkeypatch.setenv('UPSTREAM_OWNER_ID', 'test-owner')

    async def fake_execute(*_args, **_kwargs):
        return None

    async def fake_query(sql, values, access_mode='primary'):
        calls.append((sql, values, access_mode))
        return [{'next_allowed_at': datetime.now(timezone.utc)}]

    monkeypatch.setattr('lib.upstream.execute', fake_execute)
    monkeypatch.setattr('lib.upstream.query', fake_query)

    asyncio.run(initialize_upstream_egress_identity())
    acquired, _ = asyncio.run(
        try_acquire_upstream_start_slot(
            UpstreamGateSpec('arxiv_html', 0.5),
        )
    )

    assert acquired is True
    assert calls[0][1][0] == 'arxiv_html@egress:203.0.113.10'
    assert calls[0][1][2] == 'test-owner'
    _reset_upstream_egress_identity_for_tests()


@pytest.mark.parametrize('lock_key', ['azure_ocr', 'pmc_oai'])
def test_upstream_gate_keeps_account_limited_keys_global(
    monkeypatch,
    lock_key,
):
    calls = []
    _reset_upstream_egress_identity_for_tests()
    monkeypatch.setenv('UPSTREAM_EGRESS_ID', '203.0.113.10')
    monkeypatch.setenv('UPSTREAM_OWNER_ID', 'test-owner')

    async def fake_execute(*_args, **_kwargs):
        return None

    async def fake_query(sql, values, access_mode='primary'):
        calls.append((sql, values, access_mode))
        return [{'next_allowed_at': datetime.now(timezone.utc)}]

    monkeypatch.setattr('lib.upstream.execute', fake_execute)
    monkeypatch.setattr('lib.upstream.query', fake_query)

    asyncio.run(initialize_upstream_egress_identity())
    acquired, _ = asyncio.run(
        try_acquire_upstream_start_slot(
            UpstreamGateSpec(lock_key, 6.0),
        )
    )

    assert acquired is True
    assert calls[0][1][0] == lock_key
    assert calls[0][1][2] == 'test-owner'
    _reset_upstream_egress_identity_for_tests()


def test_upstream_egress_identity_fails_when_required(monkeypatch):
    _reset_upstream_egress_identity_for_tests()
    monkeypatch.delenv('UPSTREAM_EGRESS_ID', raising=False)

    async def fake_resolve():
        raise RuntimeError('no route')

    monkeypatch.setattr('lib.upstream._resolve_reflected_egress_ip', fake_resolve)

    with pytest.raises(RuntimeError, match='no route'):
        asyncio.run(initialize_upstream_egress_identity())

    _reset_upstream_egress_identity_for_tests()
