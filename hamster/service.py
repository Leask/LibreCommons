import argparse
import asyncio
import logging
import os
from typing import List, Optional

from lib.db import init_db
from lib.env import GlobalConfig, load_root_env

from .cache import MarkdownCacheWorker, build_default_markdown_cache_workers
from .cleanup import CleanupWorker
from .preprocess import DATASETS, PreprocessWorker, build_default_preprocessors
from .reporting import select_datasets
from .scheduler import HamsterScheduler


load_root_env()


logger = logging.getLogger(__name__)
ArxivOAIHarvester = None
build_pubmed_oai_harvesters = None


def build_pipeline(name: Optional[str]) -> List[object]:
    global ArxivOAIHarvester, build_pubmed_oai_harvesters
    dataset_names = select_datasets(name)

    if 'arxiv' in dataset_names and ArxivOAIHarvester is None:
        from lib.arxiv import ArxivOAIHarvester as _ArxivOAIHarvester

        ArxivOAIHarvester = _ArxivOAIHarvester
    if 'pubmed' in dataset_names and build_pubmed_oai_harvesters is None:
        from lib.pubmed import (
            build_pubmed_oai_harvesters as _build_pubmed_oai_harvesters,
        )

        build_pubmed_oai_harvesters = _build_pubmed_oai_harvesters
    tasks: List[object] = []

    for dataset in dataset_names:
        if dataset == 'arxiv':
            # arxiv_oai is metadata-only; parse/embed work belongs to a
            # separate worker path.
            tasks.append(ArxivOAIHarvester())
            tasks.extend(build_default_preprocessors([dataset]))
            tasks.extend(build_default_markdown_cache_workers([dataset]))
        elif dataset == 'pubmed':
            # PubMed metadata comes from two independent PMC OAI routes.
            # Downstream parsing/indexing is intentionally not part of this
            # metadata worker phase.
            tasks.extend(build_pubmed_oai_harvesters())
            tasks.extend(build_default_preprocessors([dataset]))
            tasks.extend(build_default_markdown_cache_workers([dataset]))

    tasks.append(CleanupWorker())

    if not tasks:
        raise ValueError('Hamster requires at least one supported dataset.')
    return tasks


def run(name: Optional[str]) -> None:
    async def _run() -> None:
        await init_db(
            min_size=1,
            max_size=1,
            primary_only=True,
            application_name=f'hamster@{os.getpid()}',
        )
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
    'CleanupWorker',
    'DATASETS',
    'MarkdownCacheWorker',
    'PreprocessWorker',
    'build_pipeline',
    'main',
    'parse_args',
    'run',
]
