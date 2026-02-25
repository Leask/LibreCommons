import asyncio
import importlib.util
import threading
import time
import unittest
from pathlib import Path

MODULE_PATH = (
    Path(__file__).resolve().parent.parent
    / "lib"
    / "nonblocking_stream.py"
)
SPEC = importlib.util.spec_from_file_location("nonblocking_stream", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC is not None and SPEC.loader is not None
SPEC.loader.exec_module(MODULE)
iter_sync_generator_nonblocking = MODULE.iter_sync_generator_nonblocking


class NonblockingStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_queue_backpressure_keeps_order(self):
        def factory():
            for idx in range(20):
                yield str(idx)

        received = []
        async for item in iter_sync_generator_nonblocking(factory, queue_maxsize=1):
            received.append(item)
            await asyncio.sleep(0.001)

        self.assertEqual(received, [str(idx) for idx in range(20)])

    async def test_yields_items_in_order(self):
        def factory():
            yield "a"
            yield "b"
            yield "c"

        received = []
        async for item in iter_sync_generator_nonblocking(factory):
            received.append(item)

        self.assertEqual(received, ["a", "b", "c"])

    async def test_propagates_worker_exception(self):
        def factory():
            yield "first"
            raise ValueError("boom")

        stream = iter_sync_generator_nonblocking(factory)
        first = await stream.__anext__()
        self.assertEqual(first, "first")

        with self.assertRaises(ValueError):
            await stream.__anext__()

    async def test_cancel_stops_worker(self):
        worker_stopped = threading.Event()

        def factory(stop_event):
            while not stop_event.is_set():
                yield "x"
                time.sleep(0.005)
            worker_stopped.set()

        async def consume_forever():
            async for _ in iter_sync_generator_nonblocking(factory):
                await asyncio.sleep(0)

        task = asyncio.create_task(consume_forever())
        await asyncio.sleep(0.05)
        task.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await task

        self.assertTrue(worker_stopped.wait(1.0))


if __name__ == "__main__":
    unittest.main()
