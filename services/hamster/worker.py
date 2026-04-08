import logging
from typing import List, Optional

from lib.arxiv import ArxivOAIHarvester
from lib.medpub import MedpubOAIHarvester

from .preprocess import DATASETS, PreprocessWorker, build_default_preprocessors
from .reporting import select_datasets
from .service import HamsterService


logger = logging.getLogger(__name__)


def build_workers(name: Optional[str]) -> List[object]:
    dataset_names = select_datasets(name)
    preprocess_by_name = {
        worker.config.name: worker
        for worker in build_default_preprocessors()
    }
    workers: List[object] = []

    for dataset in dataset_names:
        if dataset == 'arxiv':
            workers.append(ArxivOAIHarvester())
            preprocess = preprocess_by_name.get('arxiv')
            if preprocess is not None:
                workers.append(preprocess)
        elif dataset == 'medpub':
            workers.append(MedpubOAIHarvester())
            preprocess = preprocess_by_name.get('pubmed')
            if preprocess is not None:
                workers.append(preprocess)

    if not workers:
        raise ValueError(
            'Hamster requires at least one supported dataset.'
        )
    return workers


def run(name: Optional[str], page_size: int = 0) -> None:
    del page_size
    workers = build_workers(name)
    dataset_names = select_datasets(name)
    logger.info(
        'Starting hamster service for datasets: %s',
        ', '.join(dataset_names),
    )
    service = HamsterService(workers)
    service.run_forever()


run_worker = run


__all__ = [
    'DATASETS',
    'PreprocessWorker',
    'build_workers',
    'run',
    'run_worker',
]
