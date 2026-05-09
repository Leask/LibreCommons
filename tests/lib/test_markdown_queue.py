import asyncio

import lib.markdown_queue as markdown_queue
from lib.markdown_queue import (
    MarkdownPriorityItem,
    markdown_priority_item_from_identifier,
    markdown_priority_items_from_documents,
    request_markdown_priority_soon,
)


def test_markdown_priority_item_from_identifier_normalizes_supported_ids():
    arxiv_item = markdown_priority_item_from_identifier(
        'arXiv:2501.09398',
        priority=2,
    )
    pubmed_item = markdown_priority_item_from_identifier(
        'PMCID:PMC10554290',
        priority=0,
    )

    assert arxiv_item == MarkdownPriorityItem(
        unified_id='arXiv:2501.09398',
        dataset='arxiv',
        priority=2,
    )
    assert pubmed_item == MarkdownPriorityItem(
        unified_id='PMCID:PMC10554290',
        dataset='pubmed',
        priority=0,
    )
    assert markdown_priority_item_from_identifier('PMID:12345') is None
    assert markdown_priority_item_from_identifier('Policy:US-CA:' + '0' * 36) is None


def test_markdown_priority_items_from_documents_uses_result_order():
    items = markdown_priority_items_from_documents([
        {'id': 'arXiv:2501.09398'},
        {'id': 'PMCID:PMC10554290'},
        {'id': 'PMID:12345'},
    ])

    assert items == [
        MarkdownPriorityItem('arXiv:2501.09398', 'arxiv', 1),
        MarkdownPriorityItem('PMCID:PMC10554290', 'pubmed', 2),
    ]


def test_request_markdown_priority_soon_is_best_effort(monkeypatch):
    calls = []

    async def fake_enqueue(items):
        calls.append(list(items))

    monkeypatch.setattr(
        markdown_queue,
        'MARKDOWN_PRIORITY_FLUSH_DELAY_SECONDS',
        0,
    )
    monkeypatch.setattr(markdown_queue, '_pending_items', {})
    monkeypatch.setattr(markdown_queue, '_pending_flush_task', None)
    monkeypatch.setattr(
        markdown_queue,
        'enqueue_markdown_priority',
        fake_enqueue,
    )

    async def run():
        request_markdown_priority_soon([
            MarkdownPriorityItem('arXiv:2501.09398', 'arxiv', 2),
            MarkdownPriorityItem('arXiv:2501.09398', 'arxiv', 1),
        ])
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(run())

    assert calls == [[
        MarkdownPriorityItem('arXiv:2501.09398', 'arxiv', 1),
    ]]


def test_request_markdown_priority_soon_batches_bursts(monkeypatch):
    calls = []

    async def fake_enqueue(items):
        calls.append(list(items))

    monkeypatch.setattr(
        markdown_queue,
        'MARKDOWN_PRIORITY_FLUSH_DELAY_SECONDS',
        0,
    )
    monkeypatch.setattr(markdown_queue, '_pending_items', {})
    monkeypatch.setattr(markdown_queue, '_pending_flush_task', None)
    monkeypatch.setattr(
        markdown_queue,
        'enqueue_markdown_priority',
        fake_enqueue,
    )

    async def run():
        request_markdown_priority_soon([
            MarkdownPriorityItem('arXiv:2501.09398', 'arxiv', 3),
        ])
        request_markdown_priority_soon([
            MarkdownPriorityItem('PMCID:PMC10554290', 'pubmed', 2),
            MarkdownPriorityItem('arXiv:2501.09398', 'arxiv', 1),
        ])
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(run())

    assert calls == [[
        MarkdownPriorityItem('arXiv:2501.09398', 'arxiv', 1),
        MarkdownPriorityItem('PMCID:PMC10554290', 'pubmed', 2),
    ]]


def test_enqueue_markdown_priority_batch_upserts(monkeypatch):
    calls = []

    async def fake_execute_query(sql, values=None, *, access_mode='auto'):
        calls.append((sql, values, access_mode))
        return []

    monkeypatch.setattr(markdown_queue, '_storage_ready', False)
    monkeypatch.setattr(markdown_queue, 'execute_query', fake_execute_query)

    asyncio.run(markdown_queue.enqueue_markdown_priority([
        MarkdownPriorityItem('arXiv:2501.09398', 'arxiv', 2),
        MarkdownPriorityItem('PMCID:PMC10554290', 'pubmed', 1),
    ]))

    assert len(calls) == 3
    assert calls[0][0].startswith('CREATE TABLE IF NOT EXISTS')
    assert calls[1][0].startswith('CREATE INDEX IF NOT EXISTS')
    assert 'INSERT INTO' in calls[2][0]
    assert 'ON CONFLICT (unified_id) DO UPDATE' in calls[2][0]
    assert calls[2][1] == (
        'arXiv:2501.09398',
        'arxiv',
        2,
        'PMCID:PMC10554290',
        'pubmed',
        1,
    )
    assert calls[2][2] == 'primary'
