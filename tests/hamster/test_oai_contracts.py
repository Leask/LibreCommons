import asyncio
from datetime import datetime

from lib.arxiv import ArxivOAIHarvester, ArxivRecord


def test_arxiv_oai_persist_records_returns_full_stats_for_empty_batch():
    harvester = ArxivOAIHarvester()

    stats = asyncio.run(harvester.persist_records([]))

    assert stats == (0, 0, 0)


def test_arxiv_oai_persist_records_returns_full_stats_for_dryrun(monkeypatch):
    monkeypatch.setattr('lib.arxiv.GlobalConfig.DRYRUN', True)
    operations = []
    record = ArxivRecord(
        paper_id='2501.01234',
        submitter='Alice',
        title='Example',
        abstract='Abstract',
        authors=['Alice'],
        comments='',
        journal_ref='',
        doi='',
        report_no='',
        categories=['cs.LG'],
        license='',
        created=datetime(2025, 1, 1),
        updated=datetime(2025, 1, 2),
        version=1,
    )
    harvester = ArxivOAIHarvester()

    stats = asyncio.run(harvester.persist_records([record], operations))

    assert stats == (1, 0, 0)
    assert operations[0]['action'] == 'upsert_arxiv_oai_metadata'
