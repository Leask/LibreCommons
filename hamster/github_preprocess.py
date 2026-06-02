import logging
import time
from typing import Any, Awaitable, Callable, Dict, Optional
from uuid import uuid4

from lib.embedding import TEI_TOKEN_LIMIT, text_encode, trim_tokens
from lib.db import execute, query
from lib.github_repo import (
    build_github_identifier,
    GITHUB_DOCUMENT_TABLE,
    ensure_github_repo_storage,
    mark_github_document_chunks_indexed,
)
from lib.sql import build_claim_github_document_preprocess_sql
from lib.tools import ensure_document_chunk_storage, prepare_document_chunks_for_markdown
from lib.worker_claims import (
    DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    WORKER_CLAIMS_TABLE,
    release_worker_claim_safely,
)


logger = logging.getLogger(__name__)


class GitHubDocumentPreprocessWorker:
    sleep_seconds = 1
    dataset_name = 'github'

    def __init__(
        self,
        *,
        query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
        execute_fn: Callable[..., Awaitable[Any]] = execute,
        encode_fn: Callable[..., Awaitable[Optional[list]]] = text_encode,
        ensure_storage_fn: Callable[..., Awaitable[None]] = (
            ensure_github_repo_storage
        ),
        ensure_chunk_storage_fn: Callable[..., Awaitable[None]] = (
            ensure_document_chunk_storage
        ),
        prepare_chunks_fn: Callable[..., Awaitable[bool]] = (
            prepare_document_chunks_for_markdown
        ),
        mark_chunks_indexed_fn: Callable[..., Awaitable[None]] = (
            mark_github_document_chunks_indexed
        ),
        release_claim_fn: Callable[..., Awaitable[None]] = (
            release_worker_claim_safely
        ),
        worker_id: Optional[str] = None,
        lease_seconds: int = DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    ) -> None:
        self.query_fn = query_fn
        self.execute_fn = execute_fn
        self.encode_fn = encode_fn
        self.ensure_storage_fn = ensure_storage_fn
        self.ensure_chunk_storage_fn = ensure_chunk_storage_fn
        self.prepare_chunks_fn = prepare_chunks_fn
        self.mark_chunks_indexed_fn = mark_chunks_indexed_fn
        self.release_claim_fn = release_claim_fn
        self.worker_id = worker_id or str(uuid4())
        self.lease_seconds = int(lease_seconds)

    async def get_next_item(self) -> Optional[dict[str, Any]]:
        await self.ensure_storage_fn()
        await self.ensure_chunk_storage_fn()
        task_type = 'preprocess:github'
        rows = await self.query_fn(
            build_claim_github_document_preprocess_sql(
                item_table_name=GITHUB_DOCUMENT_TABLE,
                claim_table_name=WORKER_CLAIMS_TABLE,
            ),
            (
                task_type,
                task_type,
                task_type,
                self.worker_id,
                self.lease_seconds,
            ),
            access_mode='primary',
        )
        return rows[0] if rows else None

    @staticmethod
    def build_vector_text(item: dict[str, Any]) -> str:
        parts = []
        title = str(item.get('title') or '').strip()
        content = str(item.get('content') or '').strip()
        if title:
            parts.append(f'Title\n{title}')
        if content:
            parts.append(f'Content\n{content}')
        if not parts:
            return ''
        return trim_tokens('\n'.join(parts), limit=TEI_TOKEN_LIMIT)

    async def mark_attempted(self, doc_id: str) -> None:
        await self.execute_fn(
            f'UPDATE {GITHUB_DOCUMENT_TABLE} '
            f'SET updated_at = CURRENT_TIMESTAMP '
            f'WHERE id = %s::uuid',
            (doc_id,),
        )

    async def mark_success(self, doc_id: str, vector: list[float]) -> None:
        await self.execute_fn(
            f'UPDATE {GITHUB_DOCUMENT_TABLE} '
            f'SET vector = quantize_to_rabitq8(%s::vector), '
            f'updated_at = CURRENT_TIMESTAMP '
            f'WHERE id = %s::uuid',
            (vector, doc_id),
        )

    async def index_chunks(self, item: dict[str, Any]) -> bool:
        identifier = build_github_identifier(
            str(item.get('owner') or ''),
            str(item.get('repo') or ''),
            str(item.get('branch') or ''),
            str(item.get('path') or ''),
        )
        content = str(item.get('content') or '')
        content_hash = str(item.get('content_hash') or '').strip()
        if not content or not content_hash:
            return False
        await self.prepare_chunks_fn(identifier, content)
        await self.mark_chunks_indexed_fn(
            identifier,
            content_hash=content_hash,
        )
        return True

    async def process_item(self, item: dict[str, Any]) -> bool:
        doc_id = str(item.get('id') or '').strip()
        path = str(item.get('path') or '').strip()
        repo_label = (
            f"{item.get('owner') or ''}/{item.get('repo') or ''}"
            f"@{item.get('branch') or ''}"
        )
        needs_vector = bool(item.get('needs_vector'))
        chunk_content_hash = str(item.get('chunk_content_hash') or '').strip()
        content_hash = str(item.get('content_hash') or '').strip()
        needs_chunks = chunk_content_hash != content_hash
        logger.info(
            'GitHub preprocess item start doc_id=%s repo=%s path=%s '
            'needs_vector=%s needs_chunks=%s content_chars=%s',
            doc_id,
            repo_label,
            path,
            needs_vector,
            needs_chunks,
            len(str(item.get('content') or '')),
        )
        processed = False
        if needs_vector:
            vector_started_at = time.perf_counter()
            vector_text = self.build_vector_text(item)
            if not vector_text:
                logger.info(
                    'Skipping GitHub document vector generation for %s; no text',
                    item.get('path'),
                )
                await self.mark_attempted(doc_id)
                return False

            vector = await self.encode_fn(vector_text)
            if not vector:
                raise RuntimeError(
                    f'GitHub document {doc_id} returned an empty vector'
                )
            await self.mark_success(doc_id, vector)
            logger.info(
                'GitHub preprocess vector done doc_id=%s path=%s '
                'vector_text_chars=%s elapsed=%.3fs',
                doc_id,
                path,
                len(vector_text),
                time.perf_counter() - vector_started_at,
            )
            processed = True

        if needs_chunks:
            chunk_started_at = time.perf_counter()
            chunked = await self.index_chunks(item)
            logger.info(
                'GitHub preprocess chunks done doc_id=%s path=%s '
                'content_hash=%s elapsed=%.3fs',
                doc_id,
                path,
                content_hash,
                time.perf_counter() - chunk_started_at,
            )
            processed = processed or chunked

        if not processed:
            await self.mark_attempted(doc_id)
        return processed

    async def run_cycle(self) -> Optional[Dict[str, Any]]:
        cycle_started_at = time.perf_counter()
        item = await self.get_next_item()
        claim_elapsed = time.perf_counter() - cycle_started_at
        if not item:
            return None

        doc_id = str(item.get('id') or '').strip()
        claim_key = item.get('claim_key')
        stats = {'processed': 1, 'success': 0, 'skipped': 0, 'errors': 0}

        try:
            processed = await self.process_item(item)
            if processed:
                stats['success'] = 1
            else:
                stats['skipped'] = 1
        except Exception as exc:
            logger.error(
                'Error generating GitHub document vector for %s: %s',
                doc_id,
                exc,
                exc_info=True,
            )
            await self.mark_attempted(doc_id)
            stats['errors'] = 1
        finally:
            await self.release_claim_fn(
                task_key=claim_key,
                worker_id=self.worker_id,
            )

        logger.info(
            'GitHub preprocess cycle finished doc_id=%s claim_elapsed=%.3fs '
            'total_elapsed=%.3fs stats=%s',
            doc_id,
            claim_elapsed,
            time.perf_counter() - cycle_started_at,
            stats,
        )
        return {
            'dataset': self.dataset_name,
            'stats': stats,
            'operations': [],
            'active': True,
        }


__all__ = ['GitHubDocumentPreprocessWorker']
