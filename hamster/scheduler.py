import logging
import asyncio
from typing import Any, Iterable, List

from lib.env import GlobalConfig

from .reporting import emit_dryrun_payload


logger = logging.getLogger(__name__)


class HamsterScheduler:
    def __init__(
        self,
        tasks: Iterable[Any],
        *,
        idle_sleep_seconds: int = 1,
    ) -> None:
        self.tasks = list(tasks)
        self.idle_sleep_seconds = idle_sleep_seconds
        self._prepared = False

    async def prepare(self) -> None:
        if self._prepared:
            return
        self._prepared = True

    async def run_cycle(self) -> List[tuple[Any, dict[str, Any]]]:
        await self.prepare()
        task_results = await asyncio.gather(
            *(self._run_task_cycle(task) for task in self.tasks),
        )
        cycle_results = [
            (task, result)
            for task, result in zip(self.tasks, task_results)
            if result
        ]
        if GlobalConfig.DRYRUN and not cycle_results:
            logger.info('[Hamster] No datasets emitted work this cycle.')
        return cycle_results

    async def _run_task_cycle(self, task: Any) -> dict[str, Any] | None:
        try:
            result = await task.run_cycle()
        except Exception:
            logger.exception(
                'Task %s failed during cycle; scheduler will continue.',
                task.__class__.__name__,
            )
            return None
        if result:
            if GlobalConfig.DRYRUN:
                emit_dryrun_payload(task, result)
            else:
                logger.info(
                    'Task %s produced stats=%s operations=%s',
                    task.__class__.__name__,
                    result.get('stats'),
                    len(result.get('operations') or []),
                )
        return result

    async def _run_worker(self, task: Any) -> None:
        # Each worker awaits its own result before taking another task.
        # Slow OCR must not prevent unrelated OAI/cache workers advancing.
        while True:
            await self._run_task_cycle(task)
            await asyncio.sleep(self.idle_sleep_seconds)

    async def run_forever(self) -> None:
        await self.prepare()
        async with asyncio.TaskGroup() as group:
            for task in self.tasks:
                group.create_task(self._run_worker(task))


HamsterService = HamsterScheduler

__all__ = [
    'HamsterScheduler',
    'HamsterService',
]
