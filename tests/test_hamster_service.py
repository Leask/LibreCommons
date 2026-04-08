from services.hamster.reporting import select_datasets
from services.hamster.service import HamsterService
from services.hamster.worker import build_workers


class _FakeCycleWorker:
    def __init__(self, *results):
        self.results = list(results)

    def run_cycle(self, sleep=False):
        assert sleep is False
        if self.results:
            return self.results.pop(0)
        return None


def test_select_datasets_matches_feed_compatibility():
    assert select_datasets(None) == ['arxiv', 'medpub']
    assert select_datasets('feed') == ['arxiv', 'medpub']
    assert select_datasets('hamster') == ['arxiv', 'medpub']
    assert select_datasets('arxiv') == ['arxiv']


def test_service_collects_non_empty_cycle_results(monkeypatch):
    monkeypatch.setattr(
        'services.hamster.service.GlobalConfig.DRYRUN',
        False,
    )
    service = HamsterService(
        [
            _FakeCycleWorker({'dataset': 'arxiv', 'stats': {}, 'operations': []}),
            _FakeCycleWorker(None),
            _FakeCycleWorker({'dataset': 'pubmed', 'stats': {}, 'operations': []}),
        ],
        idle_sleep_seconds=0,
    )

    results = service.run_cycle()

    assert [result['dataset'] for _, result in results] == ['arxiv', 'pubmed']


def test_build_workers_attaches_harvester_and_preprocessor(monkeypatch):
    class FakeArxivHarvester:
        pass

    class FakePubmedHarvester:
        pass

    class FakePreprocessWorker:
        def __init__(self, name):
            self.config = type('Config', (), {'name': name})()

    monkeypatch.setattr(
        'services.hamster.worker.ArxivOAIHarvester',
        FakeArxivHarvester,
    )
    monkeypatch.setattr(
        'services.hamster.worker.MedpubOAIHarvester',
        FakePubmedHarvester,
    )
    monkeypatch.setattr(
        'services.hamster.worker.build_default_preprocessors',
        lambda: [
            FakePreprocessWorker('arxiv'),
            FakePreprocessWorker('pubmed'),
        ],
    )

    workers = build_workers('all')

    assert [worker.__class__.__name__ for worker in workers] == [
        'FakeArxivHarvester',
        'FakePreprocessWorker',
        'FakePubmedHarvester',
        'FakePreprocessWorker',
    ]
