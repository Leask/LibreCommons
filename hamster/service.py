import argparse
import asyncio
import logging
import os
from typing import List, Optional

from lib.db import execute, init_db, table_name
from lib.env import GlobalConfig, load_root_env
from lib.markdown_queue import ensure_markdown_priority_queue_storage
from lib.reranker import ensure_reranker_ready, reranker_startup_required
from lib.sql import build_reset_oai_progress_sql
from lib.upstream import initialize_upstream_egress_identity
from lib.upstream import upstream_process_label
from lib.worker_claims import ensure_worker_claim_storage

from .cache import MarkdownCacheWorker, build_default_markdown_cache_workers
from .cleanup import CleanupWorker
from .github_preprocess import GitHubDocumentPreprocessWorker
from .preprocess import DATASETS, PreprocessWorker, build_default_preprocessors
from .pubmed_citations import PubMedImpactMaintenanceWorker
from .reporting import select_datasets
from .scheduler import HamsterScheduler


load_root_env()


logger = logging.getLogger(__name__)
ArxivOAIHarvester = None
ArxivRSSWorker = None
GitHubRepoSyncWorker = None
build_pubmed_oai_harvesters = None
OAI_TABLE = table_name('sys_oai')
RESET_WORKERS = (
    'arxiv',
    'pubmed',
    'pubmed_pmc',
    'pubmed_pmc_fm',
)
DEFAULT_HAMSTER_DB_POOL_MAX_SIZE = 12


def _read_int_env(name: str) -> Optional[int]:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    return int(value)


def _hamster_db_pool_max_size(task_count: int) -> int:
    configured = (
        _read_int_env('HAMSTER_DB_POOL_MAX_SIZE')
        or _read_int_env('POSTGRES_POOL_MAX_SIZE')
    )
    if configured is not None:
        return max(1, configured)
    return max(DEFAULT_HAMSTER_DB_POOL_MAX_SIZE, task_count + 2)


def build_pipeline(name: Optional[str]) -> List[object]:
    global ArxivOAIHarvester
    global ArxivRSSWorker
    global GitHubRepoSyncWorker
    global build_pubmed_oai_harvesters
    dataset_names = select_datasets(name)

    if (
        'arxiv' in dataset_names
        and (ArxivOAIHarvester is None or ArxivRSSWorker is None)
    ):
        from lib.arxiv import (
            ArxivOAIHarvester as _ArxivOAIHarvester,
            ArxivRSSWorker as _ArxivRSSWorker,
        )

        if ArxivOAIHarvester is None:
            ArxivOAIHarvester = _ArxivOAIHarvester
        if ArxivRSSWorker is None:
            ArxivRSSWorker = _ArxivRSSWorker
    if (
        any(name in dataset_names for name in ('github', 'github-sync'))
        and GitHubRepoSyncWorker is None
    ):
        from lib.github_repo import (
            GitHubRepoSyncWorker as _GitHubRepoSyncWorker,
        )

        GitHubRepoSyncWorker = _GitHubRepoSyncWorker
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
            tasks.append(ArxivRSSWorker())
            tasks.append(ArxivOAIHarvester())
            tasks.extend(build_default_preprocessors([dataset]))
            tasks.extend(build_default_markdown_cache_workers([dataset]))
        elif dataset == 'github':
            tasks.append(GitHubRepoSyncWorker())
            tasks.append(GitHubDocumentPreprocessWorker())
        elif dataset == 'github-sync':
            tasks.append(GitHubRepoSyncWorker())
        elif dataset == 'github-preprocess':
            tasks.append(GitHubDocumentPreprocessWorker())
        elif dataset == 'pubmed':
            # PubMed metadata comes from two independent PMC OAI routes.
            # Downstream parsing/indexing is intentionally not part of this
            # metadata worker phase.
            tasks.extend(build_pubmed_oai_harvesters())
            tasks.extend(build_default_preprocessors([dataset]))
            tasks.extend(build_default_markdown_cache_workers([dataset]))
            tasks.append(PubMedImpactMaintenanceWorker())

    tasks.append(CleanupWorker())

    if not tasks:
        raise ValueError('Hamster requires at least one supported dataset.')
    logger.info(
        'Built hamster pipeline with %s tasks for datasets: %s',
        len(tasks),
        ', '.join(dataset_names),
    )
    return tasks


def run(name: Optional[str]) -> None:
    async def _run() -> None:
        if reranker_startup_required():
            ensure_reranker_ready()
        await initialize_upstream_egress_identity()
        tasks = build_pipeline(name)
        await init_db(
            min_size=1,
            max_size=_hamster_db_pool_max_size(len(tasks)),
            primary_only=True,
            application_name=upstream_process_label('hamster'),
        )
        await ensure_worker_claim_storage()
        await ensure_markdown_priority_queue_storage()
        dataset_names = select_datasets(name)
        logger.info(
            'Starting hamster scheduler for datasets: %s',
            ', '.join(dataset_names),
        )
        scheduler = HamsterScheduler(tasks)
        await scheduler.run_forever()

    asyncio.run(_run())


async def reset_oai_progress() -> None:
    logger.info('Starting RESET procedure...')
    logger.warning(
        'This will reset OAI progress. Document rows are no longer deleted '
        'by stage.'
    )
    logger.info('Resetting OAI progress...')
    await execute(
        build_reset_oai_progress_sql(
            table_name=OAI_TABLE,
            worker_count=len(RESET_WORKERS),
        ),
        tuple(RESET_WORKERS),
    )
    logger.info("Reset complete. Run 'python3 -m hamster' to re-fetch.")


def run_reset(*, force: bool = False) -> int:
    if not force:
        confirm = input(
            'Are you sure you want to reset OAI progress? '
            "(type 'yes' to confirm): "
        )
        if confirm.strip().lower() != 'yes':
            print('Operation cancelled.')
            return 0

    async def _run() -> None:
        await init_db(
            min_size=1,
            max_size=1,
            primary_only=True,
            application_name=f'hamster-reset@{os.getpid()}',
        )
        await reset_oai_progress()

    asyncio.run(_run())
    return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Run the hamster ingestion pipeline.',
    )
    parser.add_argument(
        'target',
        nargs='?',
        default=None,
        help='Optional dataset name, or "reset" to clear OAI progress.',
    )
    parser.add_argument(
        '-v',
        '--verbose',
        action='store_true',
        help='Enable debug logging.',
    )
    parser.add_argument(
        '-y',
        '--yes',
        action='store_true',
        help='Skip the reset confirmation prompt.',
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
    if args.target == 'reset':
        return run_reset(force=args.yes)
    run(args.target)
    return 0


__all__ = [
    'CleanupWorker',
    'DATASETS',
    'ArxivRSSWorker',
    'GitHubDocumentPreprocessWorker',
    'GitHubRepoSyncWorker',
    'MarkdownCacheWorker',
    'PreprocessWorker',
    'PubMedImpactMaintenanceWorker',
    'build_pipeline',
    'main',
    'parse_args',
    'reset_oai_progress',
    'run',
    'run_reset',
]
