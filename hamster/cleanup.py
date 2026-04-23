import logging
from typing import Any, Awaitable, Callable, Dict, Optional

from lib.db import query
from lib.retrieval import ensure_query_cache_storage
from lib.db import table_name
from lib.sql import (
    build_cleanup_sys_cache_sql,
    build_cleanup_sys_chunks_sql,
)
from lib.tools import ensure_document_chunk_storage


logger = logging.getLogger(__name__)

SYS_CHUNKS_TABLE = table_name('sys_chunks')
SYS_CACHE_TABLE = table_name('sys_cache')
DEFAULT_CHUNK_DOCUMENT_RETENTION_LIMIT = 1000
DEFAULT_CACHE_ENTRY_RETENTION_LIMIT = 100000


class CleanupWorker:
    def __init__(
        self,
        *,
        query_fn: Callable[..., Awaitable[list[dict]]] = query,
        ensure_chunk_storage_fn: Callable[..., Awaitable[None]] = (
            ensure_document_chunk_storage
        ),
        chunk_document_retention_limit: int = (
            DEFAULT_CHUNK_DOCUMENT_RETENTION_LIMIT
        ),
        cache_entry_retention_limit: int = (
            DEFAULT_CACHE_ENTRY_RETENTION_LIMIT
        ),
    ) -> None:
        self.query_fn = query_fn
        self.ensure_chunk_storage_fn = ensure_chunk_storage_fn
        self.chunk_document_retention_limit = chunk_document_retention_limit
        self.cache_entry_retention_limit = cache_entry_retention_limit
        self.dataset_name = 'cleanup'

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
        await ensure_query_cache_storage()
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

    async def run_cycle(self) -> Optional[Dict[str, Any]]:
        stats = {
            'checked': 2,
            'deleted_documents': 0,
            'deleted_chunks': 0,
            'deleted_cache_entries': 0,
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
        except Exception as exc:
            stats['errors'] = 1
            logger.error(
                'Cleanup worker failed: %s',
                exc,
                exc_info=True,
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
    'SYS_CACHE_TABLE',
    'SYS_CHUNKS_TABLE',
]
