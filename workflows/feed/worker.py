import logging
import time
from typing import List, Optional, Sequence

from lib.config import GlobalConfig
from lib.arxiv import ArxivOAIHarvester, ArxivPDFFetcher
from lib.medpub import MedpubOAIHarvester


logger = logging.getLogger(__name__)

SUPPORTED_DATASETS = {'arxiv', 'medpub'}


def _select_datasets(name: Optional[str]) -> Sequence[str]:
    if not name:
        return sorted(SUPPORTED_DATASETS)
    normalized = name.strip().lower()
    if normalized in ('', 'feed', 'all'):
        return sorted(SUPPORTED_DATASETS)
    if normalized not in SUPPORTED_DATASETS:
        raise ValueError('Feed workflow supports dataset filters: "arxiv" or "medpub".')
    return [normalized]


def run(name: Optional[str], page_size: int = 0) -> None:  # page_size kept for CLI compatibility
    dataset_names = _select_datasets(name)
    workers: List = []
    for dataset in dataset_names:
        if dataset == 'arxiv':
            workers.append(ArxivOAIHarvester())
            workers.append(ArxivPDFFetcher())
        elif dataset == 'medpub':
            workers.append(MedpubOAIHarvester())

    if not workers:
        raise ValueError('Feed workflow requires at least one supported dataset.')

    logger.info('Starting feed workflow for datasets: %s', ', '.join(dataset_names))

    index = 0
    consecutive_idle = 0
    worker_count = len(workers)

    while True:
        worker = workers[index]
        stats = worker.run_cycle(sleep=False)
        has_work = stats is not None

        index = (index + 1) % worker_count

        if has_work:
            consecutive_idle = 0
            time.sleep(worker.sleep_seconds)
            continue

        consecutive_idle += 1
        if GlobalConfig.DRYRUN and consecutive_idle >= worker_count:
            logger.info('Feed workflow exiting dry-run after all datasets reported idle.')
            break

        if not GlobalConfig.DRYRUN and consecutive_idle >= worker_count:
            sleep_seconds = max(getattr(h, 'sleep_seconds', 1) for h in workers) or 1
            logger.debug('All workers idle; sleeping for %s seconds.', sleep_seconds)
            time.sleep(sleep_seconds)
            consecutive_idle = 0


__all__ = [
    'run',
]
