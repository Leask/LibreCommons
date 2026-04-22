import logging
from typing import Any, Awaitable, Callable, Dict, Optional

from lib.db import query
from lib.retrieval import ensure_query_cache_storage
from lib.db import table_name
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
        sql = f"""
            WITH latest_documents AS (
                SELECT
                    document_id,
                    MAX(updated_at) AS last_seen
                FROM {SYS_CHUNKS_TABLE}
                GROUP BY document_id
            ),
            expired_documents AS (
                SELECT document_id
                FROM latest_documents
                ORDER BY last_seen DESC, document_id DESC
                OFFSET %s
            ),
            deleted_chunks AS (
                DELETE FROM {SYS_CHUNKS_TABLE} AS chunk
                USING expired_documents AS expired
                WHERE chunk.document_id = expired.document_id
                RETURNING chunk.document_id
            )
            SELECT
                COALESCE(
                    (SELECT COUNT(*) FROM latest_documents),
                    0
                )::int AS total_documents,
                COALESCE(
                    (SELECT COUNT(*) FROM expired_documents),
                    0
                )::int AS deleted_documents,
                COALESCE(
                    (SELECT COUNT(*) FROM deleted_chunks),
                    0
                )::int AS deleted_chunks
        """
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
        sql = f"""
            WITH total_entries AS (
                SELECT COUNT(*)::int AS total_entries
                FROM {SYS_CACHE_TABLE}
            ),
            expired_entries AS (
                SELECT id
                FROM {SYS_CACHE_TABLE}
                ORDER BY touched_at DESC, id DESC
                OFFSET %s
            ),
            deleted_entries AS (
                DELETE FROM {SYS_CACHE_TABLE} AS cache
                USING expired_entries AS expired
                WHERE cache.id = expired.id
                RETURNING cache.id
            )
            SELECT
                COALESCE(
                    (SELECT total_entries FROM total_entries),
                    0
                )::int AS total_entries,
                COALESCE(
                    (SELECT COUNT(*) FROM deleted_entries),
                    0
                )::int AS deleted_entries
        """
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
