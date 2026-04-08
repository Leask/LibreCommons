import logging
import asyncio
from typing import List, Optional

from .preprocess import DATASETS, PreprocessWorker, build_default_preprocessors
from .reporting import select_datasets
from .scheduler import HamsterScheduler


logger = logging.getLogger(__name__)
ArxivOAIHarvester = None
MedpubOAIHarvester = None


def build_pipeline(name: Optional[str]) -> List[object]:
    global ArxivOAIHarvester, MedpubOAIHarvester
    if ArxivOAIHarvester is None:
        from lib.arxiv import ArxivOAIHarvester as _ArxivOAIHarvester

        ArxivOAIHarvester = _ArxivOAIHarvester
    if MedpubOAIHarvester is None:
        from lib.medpub import MedpubOAIHarvester as _MedpubOAIHarvester

        MedpubOAIHarvester = _MedpubOAIHarvester

    dataset_names = select_datasets(name)
    preprocess_by_name = {
        processor.config.name: processor
        for processor in build_default_preprocessors()
    }
    tasks: List[object] = []

    for dataset in dataset_names:
        if dataset == 'arxiv':
            tasks.append(ArxivOAIHarvester())
            preprocess = preprocess_by_name.get('arxiv')
            if preprocess is not None:
                tasks.append(preprocess)
        elif dataset == 'medpub':
            tasks.append(MedpubOAIHarvester())
            preprocess = preprocess_by_name.get('pubmed')
            if preprocess is not None:
                tasks.append(preprocess)

    if not tasks:
        raise ValueError('Hamster requires at least one supported dataset.')
    return tasks


def run(name: Optional[str], page_size: int = 0) -> None:
    async def _run() -> None:
        del page_size
        tasks = build_pipeline(name)
        dataset_names = select_datasets(name)
        logger.info(
            'Starting hamster scheduler for datasets: %s',
            ', '.join(dataset_names),
        )
        scheduler = HamsterScheduler(tasks)
        await scheduler.run_forever()

    asyncio.run(_run())


build_workers = build_pipeline
run_worker = run

__all__ = [
    'DATASETS',
    'PreprocessWorker',
    'build_pipeline',
    'build_workers',
    'run',
    'run_worker',
]
