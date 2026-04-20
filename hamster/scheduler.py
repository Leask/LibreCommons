import logging
import asyncio
from typing import Any, Iterable, List

from lib.env import GlobalConfig
from lib.oai import ensure_oai_progress_storage

from .reporting import emit_dryrun_payload


logger = logging.getLogger(__name__)


class HamsterScheduler:
    def __init__(
        self,
        tasks: Iterable[Any],
        *,
        idle_sleep_seconds: int = 3,
    ) -> None:
        self.tasks = list(tasks)
        self.idle_sleep_seconds = idle_sleep_seconds
        self._prepared = False

    async def prepare(self) -> None:
        if self._prepared:
            return
        if any(
            getattr(task, 'requires_oai_progress_storage', False)
            for task in self.tasks
        ):
            await ensure_oai_progress_storage()
        self._prepared = True

    async def run_cycle(self) -> List[tuple[Any, dict[str, Any]]]:
        await self.prepare()
        task_results = await asyncio.gather(*[
            task.run_cycle()
            for task in self.tasks
        ])
        cycle_results = [
            (task, result)
            for task, result in zip(self.tasks, task_results)
            if result
        ]

        if GlobalConfig.DRYRUN:
            if not cycle_results:
                logger.info('[Hamster] No datasets emitted work this cycle.')
            for task, result in cycle_results:
                emit_dryrun_payload(task, result)
        else:
            for task, result in cycle_results:
                logger.info(
                    'Task %s produced stats=%s operations=%s',
                    task.__class__.__name__,
                    result.get('stats'),
                    len(result.get('operations') or []),
                )

        return cycle_results

    async def run_forever(self) -> None:
        while True:
            await self.run_cycle()
            await asyncio.sleep(self.idle_sleep_seconds)


HamsterService = HamsterScheduler

__all__ = [
    'HamsterScheduler',
    'HamsterService',
]
