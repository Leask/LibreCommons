import asyncio

import hamster.service as hamster_service

from hamster.reporting import select_datasets
from hamster.scheduler import HamsterScheduler


class _FakeCycleWorker:
    def __init__(self, *results):
        self.results = list(results)

    async def run_cycle(self, sleep=False):
        assert sleep is False
        if self.results:
            return self.results.pop(0)
        return None


def test_select_datasets_matches_supported_runtime_datasets():
    assert select_datasets(None) == ['arxiv', 'pubmed']
    assert select_datasets('feed') == ['arxiv', 'pubmed']
    assert select_datasets('hamster') == ['arxiv', 'pubmed']
    assert select_datasets('arxiv') == ['arxiv']


def test_service_collects_non_empty_cycle_results(monkeypatch):
    monkeypatch.setattr(
        'hamster.scheduler.GlobalConfig.DRYRUN',
        False,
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


def test_service_prepares_oai_progress_storage_once(monkeypatch):
    ensure_calls = []

    async def fake_ensure():
        ensure_calls.append(True)

    class FakeOAIWorker(_FakeCycleWorker):
        requires_oai_progress_storage = True

    monkeypatch.setattr(
        'hamster.scheduler.ensure_oai_progress_storage',
        fake_ensure,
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

    assert ensure_calls == [True]


def test_build_pipeline_attaches_harvester_and_preprocessor(monkeypatch):
    class FakeArxivHarvester:
        pass

    class FakePubMedHarvester:
        pass

    class FakePreprocessWorker:
        def __init__(self, name):
            self.config = type('Config', (), {'name': name})()

    monkeypatch.setattr(
        hamster_service,
        'ArxivOAIHarvester',
        FakeArxivHarvester,
    )
    monkeypatch.setattr(
        hamster_service,
        'PubMedOAIHarvester',
        FakePubMedHarvester,
    )
    monkeypatch.setattr(
        hamster_service,
        'build_default_preprocessors',
        lambda: [
            FakePreprocessWorker('arxiv'),
            FakePreprocessWorker('pubmed'),
        ],
    )

    workers = hamster_service.build_pipeline('all')

    assert [worker.__class__.__name__ for worker in workers] == [
        'FakeArxivHarvester',
        'FakePreprocessWorker',
        'FakePubMedHarvester',
        'FakePreprocessWorker',
    ]
