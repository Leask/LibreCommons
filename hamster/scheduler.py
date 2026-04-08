import logging
import time
from typing import Any, Iterable, List

from lib.config import GlobalConfig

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

    def run_cycle(self) -> List[tuple[Any, dict[str, Any]]]:
        cycle_results: List[tuple[Any, dict[str, Any]]] = []

        for task in self.tasks:
            result = task.run_cycle(sleep=False)
            if result:
                cycle_results.append((task, result))

        if GlobalConfig.DRYRUN:
            if not cycle_results:
                print('[Hamster] No datasets emitted work this cycle.')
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

    def run_forever(self) -> None:
        while True:
            self.run_cycle()
            time.sleep(self.idle_sleep_seconds)


HamsterService = HamsterScheduler

__all__ = [
    'HamsterScheduler',
    'HamsterService',
]
