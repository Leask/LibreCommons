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


def test_slow_worker_does_not_hold_other_workers_or_overlap_itself():
    async def exercise():
        started = asyncio.Event()
        released = asyncio.Event()
        progressed = asyncio.Event()
        slow_calls = 0
        fast_calls = 0

        class SlowWorker:
            async def run_cycle(self):
                nonlocal slow_calls
                slow_calls += 1
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    released.set()

        class FastWorker:
            async def run_cycle(self):
                nonlocal fast_calls
                await started.wait()
                fast_calls += 1
                if fast_calls >= 3:
                    progressed.set()

        service = HamsterScheduler(
            [SlowWorker(), FastWorker()], idle_sleep_seconds=0,
        )
        runner = asyncio.create_task(service.run_forever())
        try:
            await asyncio.wait_for(progressed.wait(), timeout=2)
            assert fast_calls >= 3
            assert slow_calls == 1
        finally:
            runner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await runner
        assert released.is_set(), 'Worker cleanup must run on cancellation'

    asyncio.run(exercise())


def test_worker_retries_after_failure_without_overlapping_cycles():
    async def exercise():
        recovered = asyncio.Event()
        calls = 0
        active = 0
        peak_active = 0

        class Worker:
            async def run_cycle(self):
                nonlocal calls, active, peak_active
                calls += 1
                active += 1
                peak_active = max(peak_active, active)
                try:
                    await asyncio.sleep(0)
                    if calls == 1:
                        raise RuntimeError('transient failure')
                    recovered.set()
                finally:
                    active -= 1

        runner = asyncio.create_task(HamsterScheduler(
            [Worker()], idle_sleep_seconds=0,
        ).run_forever())
        try:
            await asyncio.wait_for(recovered.wait(), timeout=2)
            assert calls >= 2
            assert peak_active == 1
        finally:
            runner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await runner

    asyncio.run(exercise())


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


def test_service_continues_when_single_worker_fails(monkeypatch):
    monkeypatch.setattr(
        'hamster.scheduler.GlobalConfig.DRYRUN',
        False,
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


def test_service_prepare_is_runtime_only():
    service = HamsterScheduler(
        [
            _FakeCycleWorker(None),
            _FakeCycleWorker(None),
        ],
        idle_sleep_seconds=0,
    )

    asyncio.run(service.run_cycle())
    asyncio.run(service.run_cycle())

    assert service._prepared is True


def test_build_pipeline_uses_oai_markdown_and_maintenance_workers(
    monkeypatch,
):
    class FakeArxivHarvester:
        pass

    class FakeArxivRSSWorker:
        pass

    class FakeArxivMarkdownWorker:
        pass

    class FakePubMedMarkdownWorker:
        pass

    class FakePubMedImpactMaintenanceWorker:
        pass

    class FakePubMedPMCHarvester:
        pass

    class FakePubMedPMCFMHarvester:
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
        'build_pubmed_oai_harvesters',
        lambda: [
            FakePubMedPMCHarvester(),
            FakePubMedPMCFMHarvester(),
        ],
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

    workers = hamster_service.build_pipeline('all')

    assert [worker.__class__.__name__ for worker in workers] == [
        'FakeArxivRSSWorker',
        'FakeArxivHarvester',
        'FakeArxivMarkdownWorker',
        'FakePubMedPMCHarvester',
        'FakePubMedPMCFMHarvester',
        'FakePubMedMarkdownWorker',
        'FakePubMedImpactMaintenanceWorker',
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
