import asyncio

import pytest

import hamster.service as hamster_service

from hamster.reporting import select_datasets
from hamster.scheduler import HamsterScheduler


class _FakeCycleWorker:
    def __init__(self, *results):
        self.results = list(results)

    async def run_cycle(self):
        if self.results:
            return self.results.pop(0)
        return None


class _FailingCycleWorker:
    async def run_cycle(self):
        raise RuntimeError('boom')


def test_select_datasets_matches_supported_runtime_datasets():
    expected_default = [
        'arxiv',
        'github-preprocess',
        'github-sync',
        'pubmed',
    ]
    assert select_datasets(None) == expected_default
    assert select_datasets('feed') == expected_default
    assert select_datasets('hamster') == expected_default
    assert select_datasets('arxiv') == ['arxiv']
    assert select_datasets('github-sync') == ['github-sync']
    assert select_datasets('github-preprocess') == ['github-preprocess']
    with pytest.raises(ValueError):
        select_datasets('github')


def test_service_collects_non_empty_cycle_results(monkeypatch):
    record_calls = []
    monkeypatch.setattr(
        'hamster.scheduler.GlobalConfig.DRYRUN',
        False,
    )
    monkeypatch.setattr(
        'hamster.scheduler.ensure_hamster_run_storage',
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(
        'hamster.scheduler.record_hamster_cycle_result',
        lambda worker, result: asyncio.sleep(
            0,
            result=record_calls.append((worker.__class__.__name__, result['dataset'])),
        ),
    )
    service = HamsterScheduler(
        [
            _FakeCycleWorker({'dataset': 'arxiv', 'stats': {}, 'operations': []}),
            _FakeCycleWorker(None),
            _FakeCycleWorker({'dataset': 'pubmed', 'stats': {}, 'operations': []}),
        ],
        idle_sleep_seconds=0,
    )

    results = asyncio.run(service.run_cycle())

    assert [result['dataset'] for _, result in results] == ['arxiv', 'pubmed']
    assert record_calls == [
        ('_FakeCycleWorker', 'arxiv'),
        ('_FakeCycleWorker', 'pubmed'),
    ]


def test_service_continues_when_single_worker_fails(monkeypatch):
    monkeypatch.setattr(
        'hamster.scheduler.GlobalConfig.DRYRUN',
        False,
    )
    monkeypatch.setattr(
        'hamster.scheduler.ensure_hamster_run_storage',
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(
        'hamster.scheduler.record_hamster_cycle_result',
        lambda worker, result: asyncio.sleep(0),
    )
    service = HamsterScheduler(
        [
            _FailingCycleWorker(),
            _FakeCycleWorker({'dataset': 'pubmed', 'stats': {}, 'operations': []}),
        ],
        idle_sleep_seconds=0,
    )

    results = asyncio.run(service.run_cycle())

    assert [result['dataset'] for _, result in results] == ['pubmed']


def test_service_prepares_oai_progress_storage_once(monkeypatch):
    ensure_calls = []

    async def fake_ensure():
        ensure_calls.append(True)

    async def fake_ensure_run_storage():
        ensure_calls.append('runs')

    class FakeOAIWorker(_FakeCycleWorker):
        requires_oai_progress_storage = True

    monkeypatch.setattr(
        'hamster.scheduler.ensure_oai_progress_storage',
        fake_ensure,
    )
    monkeypatch.setattr(
        'hamster.scheduler.ensure_hamster_run_storage',
        fake_ensure_run_storage,
    )
    monkeypatch.setattr(
        'hamster.scheduler.GlobalConfig.DRYRUN',
        False,
    )
    monkeypatch.setattr(
        'hamster.scheduler.record_hamster_cycle_result',
        lambda worker, result: asyncio.sleep(0),
    )
    service = HamsterScheduler(
        [
            FakeOAIWorker(None),
            _FakeCycleWorker(None),
        ],
        idle_sleep_seconds=0,
    )

    asyncio.run(service.run_cycle())
    asyncio.run(service.run_cycle())

    assert ensure_calls == ['runs', True]


def test_build_pipeline_adds_arxiv_vector_worker(monkeypatch):
    class FakeArxivHarvester:
        pass

    class FakeArxivRSSWorker:
        pass

    class FakeArxivVectorWorker:
        pass

    class FakeArxivMarkdownWorker:
        pass

    class FakePubMedVectorWorker:
        pass

    class FakePubMedMarkdownWorker:
        pass

    class FakePubMedImpactMaintenanceWorker:
        pass

    class FakePubMedPMCHarvester:
        pass

    class FakePubMedPMCFMHarvester:
        pass

    class FakeGitHubRepoSyncWorker:
        pass

    class FakeGitHubDocumentPreprocessWorker:
        pass

    class FakeCleanupWorker:
        pass

    monkeypatch.setattr(
        hamster_service,
        'ArxivOAIHarvester',
        FakeArxivHarvester,
    )
    monkeypatch.setattr(
        hamster_service,
        'ArxivRSSWorker',
        FakeArxivRSSWorker,
    )
    monkeypatch.setattr(
        hamster_service,
        'GitHubRepoSyncWorker',
        FakeGitHubRepoSyncWorker,
    )
    monkeypatch.setattr(
        hamster_service,
        'build_pubmed_oai_harvesters',
        lambda: [
            FakePubMedPMCHarvester(),
            FakePubMedPMCFMHarvester(),
        ],
    )
    monkeypatch.setattr(
        hamster_service,
        'build_default_preprocessors',
        lambda dataset_names=None: (
            [FakeArxivVectorWorker()]
            if dataset_names == ['arxiv']
            else [FakePubMedVectorWorker()]
        ),
    )
    monkeypatch.setattr(
        hamster_service,
        'build_default_markdown_cache_workers',
        lambda dataset_names=None: (
            [FakeArxivMarkdownWorker()]
            if dataset_names == ['arxiv']
            else [FakePubMedMarkdownWorker()]
        ),
    )
    monkeypatch.setattr(
        hamster_service,
        'CleanupWorker',
        FakeCleanupWorker,
    )
    monkeypatch.setattr(
        hamster_service,
        'PubMedImpactMaintenanceWorker',
        FakePubMedImpactMaintenanceWorker,
    )
    monkeypatch.setattr(
        hamster_service,
        'GitHubDocumentPreprocessWorker',
        FakeGitHubDocumentPreprocessWorker,
    )

    workers = hamster_service.build_pipeline('all')

    assert [worker.__class__.__name__ for worker in workers] == [
        'FakeArxivRSSWorker',
        'FakeArxivHarvester',
        'FakeArxivVectorWorker',
        'FakeArxivMarkdownWorker',
        'FakeGitHubDocumentPreprocessWorker',
        'FakeGitHubRepoSyncWorker',
        'FakePubMedPMCHarvester',
        'FakePubMedPMCFMHarvester',
        'FakePubMedVectorWorker',
        'FakePubMedMarkdownWorker',
        'FakePubMedImpactMaintenanceWorker',
        'FakeCleanupWorker',
    ]


def test_build_pipeline_can_split_github_workers(monkeypatch):
    class FakeGitHubRepoSyncWorker:
        pass

    class FakeGitHubDocumentPreprocessWorker:
        pass

    class FakeCleanupWorker:
        pass

    monkeypatch.setattr(
        hamster_service,
        'GitHubRepoSyncWorker',
        FakeGitHubRepoSyncWorker,
    )
    monkeypatch.setattr(
        hamster_service,
        'GitHubDocumentPreprocessWorker',
        FakeGitHubDocumentPreprocessWorker,
    )
    monkeypatch.setattr(
        hamster_service,
        'CleanupWorker',
        FakeCleanupWorker,
    )

    sync_workers = hamster_service.build_pipeline('github-sync')
    preprocess_workers = hamster_service.build_pipeline('github-preprocess')

    assert [worker.__class__.__name__ for worker in sync_workers] == [
        'FakeGitHubRepoSyncWorker',
        'FakeCleanupWorker',
    ]
    assert [worker.__class__.__name__ for worker in preprocess_workers] == [
        'FakeGitHubDocumentPreprocessWorker',
        'FakeCleanupWorker',
    ]


def test_hamster_db_pool_size_scales_with_workers(monkeypatch):
    monkeypatch.delenv('HAMSTER_DB_POOL_MAX_SIZE', raising=False)
    monkeypatch.delenv('POSTGRES_POOL_MAX_SIZE', raising=False)

    assert hamster_service._hamster_db_pool_max_size(9) == 12
    assert hamster_service._hamster_db_pool_max_size(20) == 22


def test_hamster_db_pool_size_allows_env_override(monkeypatch):
    monkeypatch.setenv('HAMSTER_DB_POOL_MAX_SIZE', '6')

    assert hamster_service._hamster_db_pool_max_size(20) == 6


def test_main_routes_reset_without_scheduler(monkeypatch):
    reset_calls = []
    run_calls = []

    monkeypatch.setattr(
        hamster_service,
        'run_reset',
        lambda *, force=False: reset_calls.append(force) or 0,
    )
    monkeypatch.setattr(
        hamster_service,
        'run',
        lambda name: run_calls.append(name),
    )

    exit_code = hamster_service.main(['reset', '--yes'])

    assert exit_code == 0
    assert reset_calls == [True]
    assert run_calls == []


def test_main_routes_dataset_run(monkeypatch):
    reset_calls = []
    run_calls = []

    monkeypatch.setattr(
        hamster_service,
        'run_reset',
        lambda *, force=False: reset_calls.append(force) or 0,
    )
    monkeypatch.setattr(
        hamster_service,
        'run',
        lambda name: run_calls.append(name),
    )

    exit_code = hamster_service.main(['arxiv'])

    assert exit_code == 0
    assert reset_calls == []
    assert run_calls == ['arxiv']


def test_run_reset_cancels_without_confirmation(monkeypatch, capsys):
    monkeypatch.setattr('builtins.input', lambda _: 'no')

    exit_code = hamster_service.run_reset()

    captured = capsys.readouterr()
    assert exit_code == 0
    assert 'Operation cancelled.' in captured.out
