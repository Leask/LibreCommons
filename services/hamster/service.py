import logging
import time
from typing import Any, Iterable, List, Optional

from lib.config import GlobalConfig

from .reporting import emit_dryrun_payload


logger = logging.getLogger(__name__)


class HamsterService:
    def __init__(
        self,
        workers: Iterable[Any],
        *,
        idle_sleep_seconds: int = 3,
    ) -> None:
        self.workers = list(workers)
        self.idle_sleep_seconds = idle_sleep_seconds

    def run_cycle(self) -> List[tuple[Any, dict[str, Any]]]:
        cycle_results: List[tuple[Any, dict[str, Any]]] = []

        for worker in self.workers:
            result = worker.run_cycle(sleep=False)
            if result:
                cycle_results.append((worker, result))

        if GlobalConfig.DRYRUN:
            if not cycle_results:
                print('[Hamster] No datasets emitted work this cycle.')
            for worker, result in cycle_results:
                emit_dryrun_payload(worker, result)
        else:
            for worker, result in cycle_results:
                logger.info(
                    'Worker %s produced stats=%s operations=%s',
                    worker.__class__.__name__,
                    result.get('stats'),
                    len(result.get('operations') or []),
                )

        return cycle_results

    def run_forever(self) -> None:
        while True:
            self.run_cycle()
            time.sleep(self.idle_sleep_seconds)
