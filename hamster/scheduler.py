import logging
import asyncio
from typing import Any, Iterable, List

from lib.env import GlobalConfig
from lib.oai import ensure_oai_progress_storage

from .audit import ensure_hamster_run_storage, record_hamster_cycle_result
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
        if not GlobalConfig.DRYRUN:
            await ensure_hamster_run_storage()
        if any(
            getattr(task, 'requires_oai_progress_storage', False)
            for task in self.tasks
        ):
            await ensure_oai_progress_storage()
        self._prepared = True

    async def run_cycle(self) -> List[tuple[Any, dict[str, Any]]]:
        await self.prepare()
        task_results = await asyncio.gather(
            *[
                task.run_cycle()
                for task in self.tasks
            ],
            return_exceptions=True,
        )
        cycle_results = [
            (task, result)
            for task, result in zip(self.tasks, task_results)
            if result and not isinstance(result, Exception)
        ]
        for task, result in zip(self.tasks, task_results):
            if isinstance(result, Exception):
                logger.exception(
                    'Task %s failed during cycle; scheduler will continue.',
                    task.__class__.__name__,
                    exc_info=result,
                )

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
                await record_hamster_cycle_result(task, result)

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
