from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from lib.db import execute_query, table_name
from lib.retrieval import parse_identifier
from lib.sql import (
    build_markdown_priority_queue_storage_statements,
    build_upsert_markdown_priority_queue_sql,
)


logger = logging.getLogger(__name__)
MARKDOWN_PRIORITY_QUEUE_TABLE = table_name('sys_md_queue')
SUPPORTED_MARKDOWN_QUEUE_DATASETS = {'arxiv', 'pubmed'}
MARKDOWN_PRIORITY_FLUSH_DELAY_SECONDS = max(
    0.0,
    float(os.getenv('MARKDOWN_PRIORITY_FLUSH_DELAY_SECONDS', '0.25')),
)
MARKDOWN_PRIORITY_BATCH_SIZE = max(
    1,
    int(os.getenv('MARKDOWN_PRIORITY_BATCH_SIZE', '200')),
)

_storage_ready = False
_storage_lock = asyncio.Lock()


@dataclass(frozen=True)
class MarkdownPriorityItem:
    unified_id: str
    dataset: str
    priority: int = 0


_pending_items: dict[str, MarkdownPriorityItem] = {}
_pending_lock = asyncio.Lock()
_pending_flush_task: asyncio.Task | None = None


async def ensure_markdown_priority_queue_storage() -> None:
    global _storage_ready
    if _storage_ready:
        return

    async with _storage_lock:
        if _storage_ready:
            return

        for statement in build_markdown_priority_queue_storage_statements(
            table_name=MARKDOWN_PRIORITY_QUEUE_TABLE,
        ):
            await execute_query(statement, access_mode='primary')
        _storage_ready = True


def markdown_priority_item_from_identifier(
    identifier: object,
    *,
    priority: int = 0,
) -> MarkdownPriorityItem | None:
    try:
        source, id_type, id_value = parse_identifier(str(identifier or ''))
    except ValueError:
        return None

    normalized_priority = max(0, int(priority))
    if source == 'arxiv':
        return MarkdownPriorityItem(
            unified_id=f'arXiv:{id_value}',
            dataset='arxiv',
            priority=normalized_priority,
        )
    if source == 'pubmed' and id_type == 'pmcid':
        return MarkdownPriorityItem(
            unified_id=f'PMCID:PMC{id_value}',
            dataset='pubmed',
            priority=normalized_priority,
        )
    return None


def markdown_priority_items_from_documents(
    documents: Sequence[Mapping[str, object]] | None,
    *,
    start_priority: int = 1,
) -> list[MarkdownPriorityItem]:
    items: list[MarkdownPriorityItem] = []
    for offset, document in enumerate(documents or []):
        item = markdown_priority_item_from_identifier(
            document.get('id'),
            priority=start_priority + offset,
        )
        if item is not None:
            items.append(item)
    return items


def _dedupe_priority_items(
    items: Iterable[MarkdownPriorityItem],
) -> list[MarkdownPriorityItem]:
    by_id: dict[str, MarkdownPriorityItem] = {}
    for item in items:
        dataset = str(item.dataset or '').strip().lower()
        unified_id = str(item.unified_id or '').strip()
        if dataset not in SUPPORTED_MARKDOWN_QUEUE_DATASETS or not unified_id:
            continue
        normalized = MarkdownPriorityItem(
            unified_id=unified_id,
            dataset=dataset,
            priority=max(0, int(item.priority)),
        )
        current = by_id.get(unified_id)
        if current is None or normalized.priority < current.priority:
            by_id[unified_id] = normalized
    return list(by_id.values())


async def enqueue_markdown_priority(
    items: Iterable[MarkdownPriorityItem],
) -> None:
    prepared = _dedupe_priority_items(items)
    if not prepared:
        return

    await ensure_markdown_priority_queue_storage()
    sql = build_upsert_markdown_priority_queue_sql(
        table_name=MARKDOWN_PRIORITY_QUEUE_TABLE,
        item_count=len(prepared),
    )
    values: list[object] = []
    for item in prepared:
        values.extend([item.unified_id, item.dataset, item.priority])
    await execute_query(sql, tuple(values), access_mode='primary')


async def _flush_pending_markdown_priority() -> None:
    global _pending_flush_task

    try:
        if MARKDOWN_PRIORITY_FLUSH_DELAY_SECONDS > 0:
            await asyncio.sleep(MARKDOWN_PRIORITY_FLUSH_DELAY_SECONDS)

        while True:
            async with _pending_lock:
                if not _pending_items:
                    _pending_flush_task = None
                    return

                pending = sorted(
                    _pending_items.values(),
                    key=lambda item: (
                        item.priority,
                        item.dataset,
                        item.unified_id,
                    ),
                )
                batch = pending[:MARKDOWN_PRIORITY_BATCH_SIZE]
                for item in batch:
                    _pending_items.pop(item.unified_id, None)

            # This queue is a latency hint only. Keep one writer active so a
            # burst of result cards cannot consume every API database
            # connection while user-facing requests are still in flight.
            await enqueue_markdown_priority(batch)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(
            'Markdown priority enqueue failed: %s',
            exc,
            exc_info=True,
        )
        async with _pending_lock:
            _pending_flush_task = None


async def _queue_markdown_priority(
    prepared: Sequence[MarkdownPriorityItem],
) -> None:
    if not prepared:
        return

    global _pending_flush_task
    async with _pending_lock:
        for item in prepared:
            current = _pending_items.get(item.unified_id)
            if current is None or item.priority < current.priority:
                _pending_items[item.unified_id] = item

        if _pending_flush_task is None or _pending_flush_task.done():
            _pending_flush_task = asyncio.create_task(
                _flush_pending_markdown_priority()
            )


def request_markdown_priority_soon(
    items: Iterable[MarkdownPriorityItem],
) -> None:
    prepared = _dedupe_priority_items(items)
    if not prepared:
        return

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.debug('No event loop available for markdown priority enqueue.')
        return

    task = loop.create_task(_queue_markdown_priority(prepared))

    def log_failure(done: asyncio.Task) -> None:
        try:
            done.result()
        except asyncio.CancelledError:
            logger.debug('Markdown priority enqueue task was cancelled.')
        except Exception as exc:
            logger.warning(
                'Markdown priority enqueue failed: %s',
                exc,
                exc_info=True,
            )

    task.add_done_callback(log_failure)


def request_markdown_priority_for_documents_soon(
    documents: Sequence[Mapping[str, object]] | None,
    *,
    start_priority: int = 1,
) -> None:
    request_markdown_priority_soon(
        markdown_priority_items_from_documents(
            documents,
            start_priority=start_priority,
        )
    )


__all__ = [
    'MARKDOWN_PRIORITY_QUEUE_TABLE',
    'MarkdownPriorityItem',
    'enqueue_markdown_priority',
    'ensure_markdown_priority_queue_storage',
    'markdown_priority_item_from_identifier',
    'markdown_priority_items_from_documents',
    'request_markdown_priority_for_documents_soon',
    'request_markdown_priority_soon',
]
