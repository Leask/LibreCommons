from typing import Any, Awaitable, Callable, Optional

from lib.embedding import TEI_TOKEN_LIMIT, text_encode, trim_tokens
from lib.db import execute, query
from lib.github_repo import (
    GITHUB_DOCUMENT_TABLE,
    ensure_github_repo_storage,
    get_github_markdown_from_cache_or_source,
)
from lib.sql import build_claim_github_document_preprocess_sql
from lib.worker_claims import (
    DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    WORKER_CLAIMS_TABLE,
    release_worker_claim_safely,
)

from .preprocess import DatasetConfig, PreprocessWorker


class GitHubDocumentPreprocessWorker(PreprocessWorker):
    sleep_seconds = 1
    dataset_name = 'github'
    config = DatasetConfig(
        name='github',
        table_name=GITHUB_DOCUMENT_TABLE,
        pk_field='id',
        id_template='GitHub:{id}',
    )

    def __init__(
        self,
        *,
        query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
        execute_fn: Callable[..., Awaitable[Any]] = execute,
        encode_fn: Callable[..., Awaitable[Optional[list]]] = text_encode,
        ensure_storage_fn: Callable[..., Awaitable[None]] = (
            ensure_github_repo_storage
        ),
        release_claim_fn: Callable[..., Awaitable[None]] = (
            release_worker_claim_safely
        ),
        markdown_fn: Callable[
            [dict[str, Any]],
            Awaitable[Optional[str]],
        ] = get_github_markdown_from_cache_or_source,
        worker_id: Optional[str] = None,
        lease_seconds: int = DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    ) -> None:
        super().__init__(
            self.config,
            query_fn=query_fn,
            execute_fn=execute_fn,
            encode_fn=encode_fn,
            release_claim_fn=release_claim_fn,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
        )
        self.ensure_storage_fn = ensure_storage_fn
        self.markdown_fn = markdown_fn

    async def get_next_item(self) -> Optional[dict[str, Any]]:
        await self.ensure_storage_fn()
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

    async def process_item(self, item: dict[str, Any]) -> bool:
        try:
            markdown = await self.markdown_fn(item)
        except Exception:
            markdown = None
        if not markdown:
            await self.mark_attempted(item['id'])
            return False

        return await super().process_item({**item, 'content': markdown})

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


__all__ = ['GitHubDocumentPreprocessWorker']
