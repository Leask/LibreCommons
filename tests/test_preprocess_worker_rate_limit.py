from workflows.preprocess.worker import DatasetConfig, PreprocessWorker
import workflows.preprocess.worker as worker_module


def test_preprocess_worker_sleeps_between_documents(monkeypatch):
    config = DatasetConfig(
        name='arxiv',
        table_name='ts_arxiv',
        pk_field='id',
        id_prefix='arxiv:id',
    )
    worker = PreprocessWorker(config)

    monkeypatch.setattr(
        worker,
        'get_unprocessed',
        lambda: [{'id': 1}, {'id': 2}, {'id': 3}],
    )

    prepared = []
    updates = []
    sleeps = []

    async def fake_get_document_ready(document_id):
        prepared.append(document_id)

    def fake_execute(sql, values):
        updates.append((sql, values))

    def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(worker_module, 'get_document_ready', fake_get_document_ready)
    monkeypatch.setattr(worker_module, 'execute', fake_execute)
    monkeypatch.setattr(worker_module.time, 'sleep', fake_sleep)

    result = worker.run_cycle(sleep=False)

    assert result == {'stats': {'processed': 3, 'success': 3, 'errors': 0}}
    assert prepared == ['arxiv:id:1', 'arxiv:id:2', 'arxiv:id:3']
    assert len(updates) == 3
    assert sleeps == [worker.document_sleep_seconds, worker.document_sleep_seconds]
