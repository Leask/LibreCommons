import logging
from typing import Any, Awaitable, Callable, Dict, Optional
from uuid import uuid4

from lib.db import query
from lib.retrieval import ensure_query_cache_storage
from lib.db import table_name
from lib.sql import (
    build_cleanup_hamster_runs_sql,
    build_cleanup_sys_cache_sql,
    build_cleanup_sys_chunks_sql,
)
from lib.tools import ensure_document_chunk_storage
from lib.worker_claims import (
    DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    release_worker_claim_safely,
    try_claim_worker_task,
)
from .audit import HAMSTER_RUNS_TABLE, ensure_hamster_run_storage


logger = logging.getLogger(__name__)

SYS_CHUNKS_TABLE = table_name('sys_chunks')
SYS_CACHE_TABLE = table_name('sys_cache')
DEFAULT_CHUNK_DOCUMENT_RETENTION_LIMIT = 1000
DEFAULT_CACHE_ENTRY_RETENTION_LIMIT = 100000
DEFAULT_HAMSTER_RUN_RETENTION_DAYS = 30


class CleanupWorker:
    def __init__(
        self,
        *,
        query_fn: Callable[..., Awaitable[list[dict]]] = query,
        ensure_chunk_storage_fn: Callable[..., Awaitable[None]] = (
            ensure_document_chunk_storage
        ),
        ensure_cache_storage_fn: Callable[..., Awaitable[None]] = (
            ensure_query_cache_storage
        ),
        ensure_hamster_run_storage_fn: Callable[..., Awaitable[None]] = (
            ensure_hamster_run_storage
        ),
        chunk_document_retention_limit: int = (
            DEFAULT_CHUNK_DOCUMENT_RETENTION_LIMIT
        ),
        cache_entry_retention_limit: int = (
            DEFAULT_CACHE_ENTRY_RETENTION_LIMIT
        ),
        hamster_run_retention_days: int = DEFAULT_HAMSTER_RUN_RETENTION_DAYS,
        claim_fn: Callable[..., Awaitable[bool]] = try_claim_worker_task,
        release_claim_fn: Callable[..., Awaitable[None]] = (
            release_worker_claim_safely
        ),
        worker_id: Optional[str] = None,
        lease_seconds: int = DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    ) -> None:
        self.query_fn = query_fn
        self.ensure_chunk_storage_fn = ensure_chunk_storage_fn
        self.ensure_cache_storage_fn = ensure_cache_storage_fn
        self.ensure_hamster_run_storage_fn = ensure_hamster_run_storage_fn
        self.chunk_document_retention_limit = chunk_document_retention_limit
        self.cache_entry_retention_limit = cache_entry_retention_limit
        self.hamster_run_retention_days = hamster_run_retention_days
        self.claim_fn = claim_fn
        self.release_claim_fn = release_claim_fn
        self.worker_id = worker_id or str(uuid4())
        self.lease_seconds = int(lease_seconds)
        self.dataset_name = 'cleanup'
        self.claim_key = 'maintenance:cleanup'

    async def cleanup_sys_chunks(self) -> dict[str, int]:
        await self.ensure_chunk_storage_fn()
        sql = build_cleanup_sys_chunks_sql(table_name=SYS_CHUNKS_TABLE)
        rows = await self.query_fn(
            sql,
            (self.chunk_document_retention_limit,),
            access_mode='primary',
        )
        row = rows[0] if rows else {}
        return {
            'total_documents': int(row.get('total_documents') or 0),
            'deleted_documents': int(row.get('deleted_documents') or 0),
            'deleted_chunks': int(row.get('deleted_chunks') or 0),
        }

    async def cleanup_sys_cache(self) -> dict[str, int]:
        await self.ensure_cache_storage_fn()
        sql = build_cleanup_sys_cache_sql(table_name=SYS_CACHE_TABLE)
        rows = await self.query_fn(
            sql,
            (self.cache_entry_retention_limit,),
            access_mode='primary',
        )
        row = rows[0] if rows else {}
        return {
            'total_entries': int(row.get('total_entries') or 0),
            'deleted_entries': int(row.get('deleted_entries') or 0),
        }

    async def cleanup_hamster_runs(self) -> dict[str, int]:
        await self.ensure_hamster_run_storage_fn()
        rows = await self.query_fn(
            build_cleanup_hamster_runs_sql(table_name=HAMSTER_RUNS_TABLE),
            (self.hamster_run_retention_days,),
            access_mode='primary',
        )
        row = rows[0] if rows else {}
        return {
            'total_entries': int(row.get('total_entries') or 0),
            'deleted_entries': int(row.get('deleted_entries') or 0),
        }

    async def run_cycle(self) -> Optional[Dict[str, Any]]:
        claimed = await self.claim_fn(
            task_key=self.claim_key,
            task_type=self.dataset_name,
            worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
        )
        if not claimed:
            return None

        stats = {
            'checked': 3,
            'deleted_documents': 0,
            'deleted_chunks': 0,
            'deleted_cache_entries': 0,
            'deleted_run_entries': 0,
            'errors': 0,
        }

        try:
            chunk_stats = await self.cleanup_sys_chunks()
            stats.update({
                'deleted_documents': chunk_stats['deleted_documents'],
                'deleted_chunks': chunk_stats['deleted_chunks'],
            })
            logger.info(
                'Cleanup sys_chunks: total_documents=%s deleted_documents=%s '
                'deleted_chunks=%s retained_documents=%s',
                chunk_stats['total_documents'],
                chunk_stats['deleted_documents'],
                chunk_stats['deleted_chunks'],
                min(
                    chunk_stats['total_documents'],
                    self.chunk_document_retention_limit,
                ),
            )

            cache_stats = await self.cleanup_sys_cache()
            stats['deleted_cache_entries'] = cache_stats['deleted_entries']
            logger.info(
                'Cleanup sys_cache: total_entries=%s deleted_entries=%s '
                'retained_entries=%s',
                cache_stats['total_entries'],
                cache_stats['deleted_entries'],
                min(
                    cache_stats['total_entries'],
                    self.cache_entry_retention_limit,
                ),
            )

            run_stats = await self.cleanup_hamster_runs()
            stats['deleted_run_entries'] = run_stats['deleted_entries']
            logger.info(
                'Cleanup sys_hamster_runs: total_entries=%s deleted_entries=%s '
                'retained_days=%s',
                run_stats['total_entries'],
                run_stats['deleted_entries'],
                self.hamster_run_retention_days,
            )
        except Exception as exc:
            stats['errors'] = 1
            logger.error(
                'Cleanup worker failed: %s',
                exc,
                exc_info=True,
            )
        finally:
            await self.release_claim_fn(
                task_key=self.claim_key,
                worker_id=self.worker_id,
            )

        return {
            'dataset': self.dataset_name,
            'stats': stats,
            'operations': [],
            'active': True,
        }


__all__ = [
    'CleanupWorker',
    'DEFAULT_CACHE_ENTRY_RETENTION_LIMIT',
    'DEFAULT_CHUNK_DOCUMENT_RETENTION_LIMIT',
    'DEFAULT_HAMSTER_RUN_RETENTION_DAYS',
    'SYS_CACHE_TABLE',
    'SYS_CHUNKS_TABLE',
]
