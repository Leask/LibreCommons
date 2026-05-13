import logging
import os
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Sequence
from uuid import uuid4

from lib.arxiv import (
    get_arxiv_markdown_content,
)
from lib.db import execute, query, table_name
from lib.document import cached_markdown
from lib.markdown_queue import MARKDOWN_PRIORITY_QUEUE_TABLE
from lib.pubmed import (
    get_pubmed_markdown_content,
)
from lib.retrieval import parse_identifier
from lib.sql import (
    build_claim_markdown_backfill_item_sql,
    build_claim_markdown_priority_queue_item_sql,
    build_delete_markdown_priority_queue_item_sql,
)
from lib.upstream import UpstreamBusyError, upstream_request_priority
from lib.worker_claims import (
    DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    WORKER_CLAIMS_TABLE,
    release_worker_claim_safely,
)


logger = logging.getLogger(__name__)
CacheEnsureStatus = Literal['success', 'deferred', 'missing']
DEFAULT_MARKDOWN_CACHE_WORKER_COUNT = 1


@dataclass(frozen=True)
class MarkdownCacheConfig:
    name: str
    table_name: str
    pk_field: str
    id_template: str
    ensure_cache: Callable[[str], Awaitable[tuple[Optional[str], Optional[str]]]]
    missing_cache_is_error: bool = True


DATASETS = [
    MarkdownCacheConfig(
        name='arxiv',
        table_name=table_name('data_arxiv'),
        pk_field='id',
        id_template='arxiv:{id}',
        ensure_cache=lambda document_id: get_arxiv_markdown_content(
            document_id,
            return_content=False,
        ),
    ),
    MarkdownCacheConfig(
        name='pubmed',
        table_name=table_name('data_pubmed'),
        pk_field='pmcid',
        id_template='PMCID:PMC{id}',
        ensure_cache=lambda document_id: get_pubmed_markdown_content(
            document_id,
            return_content=False,
        ),
        missing_cache_is_error=False,
    ),
]


def _read_markdown_worker_count() -> int:
    value = os.getenv('HAMSTER_MARKDOWN_WORKERS_PER_DATASET', '').strip()
    if not value:
        return DEFAULT_MARKDOWN_CACHE_WORKER_COUNT
    return max(1, int(value))


class MarkdownCacheWorker:
    def __init__(
        self,
        config: MarkdownCacheConfig,
        *,
        query_fn: Callable[..., Awaitable[List[dict]]] = query,
        execute_fn: Callable[..., Awaitable[Any]] = execute,
        cached_markdown_fn: Callable[..., Awaitable[Any]] = cached_markdown,
        release_claim_fn: Callable[..., Awaitable[None]] = (
            release_worker_claim_safely
        ),
        worker_id: Optional[str] = None,
        lease_seconds: int = DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    ) -> None:
        self.config = config
        self.query_fn = query_fn
        self.execute_fn = execute_fn
        self.cached_markdown_fn = cached_markdown_fn
        self.release_claim_fn = release_claim_fn
        self.worker_id = worker_id or str(uuid4())
        self.lease_seconds = int(lease_seconds)
        self.dataset_name = config.name

    async def get_next_item(self) -> Optional[dict]:
        while True:
            queue_task_type = f'markdown_priority:{self.config.name}'
            queue_rows = await self.query_fn(
                build_claim_markdown_priority_queue_item_sql(
                    queue_table_name=MARKDOWN_PRIORITY_QUEUE_TABLE,
                    claim_table_name=WORKER_CLAIMS_TABLE,
                ),
                (
                    queue_task_type,
                    self.config.name,
                    queue_task_type,
                    queue_task_type,
                    self.worker_id,
                    self.lease_seconds,
                ),
                access_mode='primary',
            )
            if not queue_rows:
                break

            queue_row = queue_rows[0]
            queue_id = str(queue_row.get('unified_id') or '').strip()
            claim_key = queue_row.get('claim_key')
            try:
                source, id_type, id_value = parse_identifier(queue_id)
            except ValueError:
                try:
                    await self.delete_priority_item(queue_id)
                finally:
                    await self.release_claim_fn(
                        task_key=claim_key,
                        worker_id=self.worker_id,
                    )
                continue
            if source != self.config.name:
                try:
                    await self.delete_priority_item(queue_id)
                finally:
                    await self.release_claim_fn(
                        task_key=claim_key,
                        worker_id=self.worker_id,
                    )
                continue
            if source == 'pubmed' and id_type != 'pmcid':
                try:
                    await self.delete_priority_item(queue_id)
                finally:
                    await self.release_claim_fn(
                        task_key=claim_key,
                        worker_id=self.worker_id,
                    )
                continue
            return {
                'id': id_value,
                'document_id': self.document_id_for(id_value),
                'queue_unified_id': queue_id,
                'claim_key': claim_key,
            }

        backfill_task_type = f'markdown_backfill:{self.config.name}'
        rows = await self.query_fn(
            build_claim_markdown_backfill_item_sql(
                item_table_name=self.config.table_name,
                claim_table_name=WORKER_CLAIMS_TABLE,
                pk_field=self.config.pk_field,
            ),
            (
                backfill_task_type,
                backfill_task_type,
                backfill_task_type,
                self.worker_id,
                self.lease_seconds,
            ),
            access_mode='primary',
        )
        return rows[0] if rows else None

    def document_id_for(self, pk_val: Any) -> str:
        return self.config.id_template.format(id=pk_val)

    async def delete_priority_item(self, unified_id: str) -> None:
        await self.execute_fn(
            build_delete_markdown_priority_queue_item_sql(
                table_name=MARKDOWN_PRIORITY_QUEUE_TABLE,
            ),
            (unified_id,),
        )

    async def touch_updated_at(self, pk_val: Any) -> None:
        await self.execute_fn(
            f'UPDATE {self.config.table_name} '
            f'SET updated_at = CURRENT_TIMESTAMP '
            f'WHERE {self.config.pk_field} = %s',
            (pk_val,),
        )

    async def ensure_cached(
        self,
        pk_val: Any,
        *,
        document_id: Optional[str] = None,
    ) -> CacheEnsureStatus:
        document_id = document_id or self.document_id_for(pk_val)
        cached = await self.cached_markdown_fn(document_id)
        if cached:
            return 'success'

        try:
            with upstream_request_priority('background'):
                await self.config.ensure_cache(document_id)
        except UpstreamBusyError:
            return 'deferred'

        cached = await self.cached_markdown_fn(document_id)
        if not cached:
            if not self.config.missing_cache_is_error:
                logger.info(
                    'No markdown cache available for %s:%s',
                    self.config.name,
                    pk_val,
                )
                return 'missing'
            raise RuntimeError(
                f'{self.config.name}:{pk_val} did not populate markdown cache'
            )
        return 'success'

    async def run_cycle(self) -> Optional[Dict[str, Any]]:
        item = await self.get_next_item()
        if not item:
            return None

        stats = {'processed': 1, 'success': 0, 'deferred': 0, 'errors': 0}
        pk_val = item['id']
        document_id = item.get('document_id')
        queue_unified_id = item.get('queue_unified_id')
        claim_key = item.get('claim_key')
        should_touch = True
        should_delete_priority_item = False

        try:
            status = await self.ensure_cached(
                pk_val,
                document_id=document_id,
            )
            if status == 'success':
                should_delete_priority_item = True
                stats['success'] = 1
                logger.info(
                    'Ensured markdown cache for %s:%s',
                    self.config.name,
                    pk_val,
                )
            elif status == 'deferred':
                stats['deferred'] = 1
                should_touch = False
                logger.debug(
                    'Deferred markdown cache for %s:%s due to upstream gate',
                    self.config.name,
                    pk_val,
                )
            else:
                should_delete_priority_item = True
        except Exception as exc:
            logger.error(
                'Error ensuring markdown cache for %s:%s: %s',
                self.config.name,
                pk_val,
                exc,
                exc_info=True,
            )
            stats['errors'] = 1
            should_delete_priority_item = True
        finally:
            try:
                if should_touch:
                    await self.touch_updated_at(pk_val)
                if queue_unified_id and should_delete_priority_item:
                    await self.delete_priority_item(queue_unified_id)
            finally:
                await self.release_claim_fn(
                    task_key=claim_key,
                    worker_id=self.worker_id,
                )

        logger.info('Cycle finished (%s markdown): %s', self.config.name, stats)
        return {
            'dataset': self.config.name,
            'stats': stats,
            'operations': [],
            'active': True,
        }


def build_default_markdown_cache_workers(
    dataset_names: Optional[Sequence[str]] = None,
    *,
    worker_count: Optional[int] = None,
) -> List[MarkdownCacheWorker]:
    allowed = (
        {name.strip().lower() for name in dataset_names}
        if dataset_names
        else None
    )
    count = max(1, worker_count or _read_markdown_worker_count())
    return [
        MarkdownCacheWorker(cfg)
        for cfg in DATASETS
        if allowed is None or cfg.name in allowed
        for _ in range(count)
    ]
