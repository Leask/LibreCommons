import asyncio
import threading
import time

from lib.ordered_executor import OrderedAsyncExecutor


def test_ordered_executor_keeps_event_loop_responsive():
    executor = OrderedAsyncExecutor('test-responsive')
    release = threading.Event()

    def blocking_work() -> bool:
        return release.wait(timeout=1.0)

    async def run_test() -> None:
        loop = asyncio.get_running_loop()
        loop.call_later(0.02, release.set)
        assert await executor.run(blocking_work)

    asyncio.run(run_test())


def test_ordered_executor_preserves_waiter_order():
    executor = OrderedAsyncExecutor('test-fifo')
    first_started = threading.Event()
    release_first = threading.Event()
    start_order = []

    def blocking_work(value: int) -> int:
        start_order.append(value)
        if value == 1:
            first_started.set()
            assert release_first.wait(timeout=1.0)
        time.sleep(0.01)
        return value

    async def run_test() -> None:
        first = asyncio.create_task(executor.run(blocking_work, 1))
        assert await asyncio.to_thread(first_started.wait, 1.0)

        second = asyncio.create_task(executor.run(blocking_work, 2))
        await asyncio.sleep(0)
        third = asyncio.create_task(executor.run(blocking_work, 3))
        await asyncio.sleep(0)
        release_first.set()

        assert await asyncio.gather(first, second, third) == [1, 2, 3]

    asyncio.run(run_test())
    assert start_order == [1, 2, 3]
