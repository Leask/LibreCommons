import argparse
import asyncio
import logging
from typing import List, Optional

from lib.env import GlobalConfig, load_root_env

from .preprocess import DATASETS, PreprocessWorker, build_default_preprocessors
from .reporting import select_datasets
from .scheduler import HamsterScheduler


load_root_env()


logger = logging.getLogger(__name__)
ArxivOAIHarvester = None
PubMedOAIHarvester = None


def build_pipeline(name: Optional[str]) -> List[object]:
    global ArxivOAIHarvester, PubMedOAIHarvester
    if ArxivOAIHarvester is None:
        from lib.arxiv import ArxivOAIHarvester as _ArxivOAIHarvester

        ArxivOAIHarvester = _ArxivOAIHarvester
    if PubMedOAIHarvester is None:
        from lib.pubmed import PubMedOAIHarvester as _PubMedOAIHarvester

        PubMedOAIHarvester = _PubMedOAIHarvester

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
        elif dataset == 'pubmed':
            tasks.append(PubMedOAIHarvester())
            preprocess = preprocess_by_name.get('pubmed')
            if preprocess is not None:
                tasks.append(preprocess)

    if not tasks:
        raise ValueError('Hamster requires at least one supported dataset.')
    return tasks


def run(name: Optional[str]) -> None:
    async def _run() -> None:
        tasks = build_pipeline(name)
        dataset_names = select_datasets(name)
        logger.info(
            'Starting hamster scheduler for datasets: %s',
            ', '.join(dataset_names),
        )
        scheduler = HamsterScheduler(tasks)
        await scheduler.run_forever()

    asyncio.run(_run())


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Run the hamster ingestion pipeline.',
    )
    parser.add_argument(
        'dataset',
        nargs='?',
        default=None,
        help='Optional dataset name, for example arxiv or pubmed.',
    )
    parser.add_argument(
        '-v',
        '--verbose',
        action='store_true',
        help='Enable debug logging.',
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    if args.verbose:
        GlobalConfig.set_log_level(logging.DEBUG)
    logging.basicConfig(
        level=GlobalConfig.LOG_LEVEL,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    )
    run(args.dataset)
    return 0


__all__ = [
    'DATASETS',
    'PreprocessWorker',
    'build_pipeline',
    'main',
    'parse_args',
    'run',
]
