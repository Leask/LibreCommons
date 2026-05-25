import pytest

from lib.expiring_locks import AsyncExpiringLockMap


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_expiring_lock_map_reuses_active_key():
    now = 0.0
    locks = AsyncExpiringLockMap(
        ttl_seconds=3600.0,
        clock=lambda: now,
    )

    first = await locks.get('document-a')
    second = await locks.get('document-a')

    assert first is second
    assert await locks.size() == 1


@pytest.mark.anyio
async def test_expiring_lock_map_prunes_old_unlocked_keys():
    now = 0.0

    def clock():
        return now

    locks = AsyncExpiringLockMap(ttl_seconds=3600.0, clock=clock)
    old_lock = await locks.get('document-a')

    now = 3601.0
    new_lock = await locks.get('document-b')

    assert old_lock is not new_lock
    assert await locks.size() == 1


@pytest.mark.anyio
async def test_expiring_lock_map_keeps_locked_expired_keys():
    now = 0.0

    def clock():
        return now

    locks = AsyncExpiringLockMap(ttl_seconds=3600.0, clock=clock)
    old_lock = await locks.get('document-a')

    await old_lock.acquire()
    try:
        now = 3601.0
        await locks.get('document-b')

        assert await locks.size() == 2
    finally:
        old_lock.release()
