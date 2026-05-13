import logging
import os
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence
from uuid import uuid4

from lib.embedding import TEI_TOKEN_LIMIT, text_encode, trim_tokens
from lib.db import execute, query
from lib.db import table_name
from lib.sql import build_claim_preprocess_item_sql
from lib.worker_claims import (
    DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    WORKER_CLAIMS_TABLE,
    release_worker_claim_safely,
)

from .postprocess import _build_paper_vector_parts


logger = logging.getLogger(__name__)
DEFAULT_PREPROCESS_WORKER_COUNT = 1


@dataclass(frozen=True)
class DatasetConfig:
    name: str
    table_name: str
    pk_field: str
    id_template: str


DATASETS = [
    DatasetConfig(
        name='arxiv',
        table_name=table_name('data_arxiv'),
        pk_field='id',
        id_template='arxiv:{id}',
    ),
    DatasetConfig(
        name='pubmed',
        table_name=table_name('data_pubmed'),
        pk_field='pmcid',
        id_template='PMCID:PMC{id}',
    ),
]


def _read_preprocess_worker_count() -> int:
    value = os.getenv('HAMSTER_PREPROCESS_WORKERS_PER_DATASET', '').strip()
    if not value:
        return DEFAULT_PREPROCESS_WORKER_COUNT
    return max(1, int(value))


class PreprocessWorker:
    sleep_seconds = 1

    def __init__(
        self,
        config: DatasetConfig,
        *,
        query_fn: Callable[..., Awaitable[List[dict]]] = query,
        execute_fn: Callable[..., Awaitable[Any]] = execute,
        encode_fn: Callable[..., Awaitable[Optional[list]]] = text_encode,
        release_claim_fn: Callable[..., Awaitable[None]] = (
            release_worker_claim_safely
        ),
        worker_id: Optional[str] = None,
        lease_seconds: int = DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    ) -> None:
        self.config = config
        self.query_fn = query_fn
        self.execute_fn = execute_fn
        self.encode_fn = encode_fn
        self.release_claim_fn = release_claim_fn
        self.worker_id = worker_id or str(uuid4())
        self.lease_seconds = int(lease_seconds)
        self.dataset_name = config.name

    async def get_next_item(self) -> Optional[dict]:
        task_type = f'preprocess:{self.config.name}'
        rows = await self.query_fn(
            build_claim_preprocess_item_sql(
                item_table_name=self.config.table_name,
                claim_table_name=WORKER_CLAIMS_TABLE,
                pk_field=self.config.pk_field,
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
    def build_vector_text(item: dict) -> str:
        vector_parts = _build_paper_vector_parts(
            title=item.get('title') or '',
            abstract=item.get('abstract') or '',
            introduction=item.get('introduction') or '',
        )
        if not vector_parts:
            return ''
        return trim_tokens('\n'.join(vector_parts), limit=TEI_TOKEN_LIMIT)

    async def mark_attempted(self, pk_val: Any) -> None:
        await self.execute_fn(
            f'UPDATE {self.config.table_name} '
            f'SET updated_at = CURRENT_TIMESTAMP '
            f'WHERE {self.config.pk_field} = %s',
            (pk_val,),
        )

    async def mark_success(self, pk_val: Any, vector: list) -> None:
        await self.execute_fn(
            f'UPDATE {self.config.table_name} '
            f'SET vector = quantize_to_rabitq8(%s::vector), '
            f'updated_at = CURRENT_TIMESTAMP '
            f'WHERE {self.config.pk_field} = %s',
            (vector, pk_val),
        )

    async def process_item(self, item: dict) -> bool:
        pk_val = item['id']
        vector_text = self.build_vector_text(item)
        if not vector_text:
            logger.info(
                'Skipping vector generation for %s:%s; no vector text',
                self.config.name,
                pk_val,
            )
            await self.mark_attempted(pk_val)
            return False

        vector = await self.encode_fn(vector_text)
        if not vector:
            raise RuntimeError(
                f'{self.config.name}:{pk_val} returned an empty vector'
            )

        await self.mark_success(pk_val, vector)
        return True

    async def run_cycle(self) -> Optional[Dict[str, Any]]:
        item = await self.get_next_item()
        if not item:
            return None

        stats = {'processed': 1, 'success': 0, 'skipped': 0, 'errors': 0}
        pk_val = item['id']
        claim_key = item.get('claim_key')

        try:
            processed = await self.process_item(item)
            if processed:
                stats['success'] = 1
                logger.info(
                    'Successfully generated vector for %s:%s',
                    self.config.name,
                    pk_val,
                )
            else:
                stats['skipped'] = 1
        except Exception as exc:
            logger.error(
                'Error generating vector for %s:%s: %s',
                self.config.name,
                pk_val,
                exc,
                exc_info=True,
            )
            await self.mark_attempted(pk_val)
            stats['errors'] = 1
        finally:
            await self.release_claim_fn(
                task_key=claim_key,
                worker_id=self.worker_id,
            )

        logger.info('Cycle finished (%s): %s', self.config.name, stats)
        return {
            'dataset': self.config.name,
            'stats': stats,
            'operations': [],
            'active': True,
        }


def build_default_preprocessors(
    dataset_names: Optional[Sequence[str]] = None,
    *,
    worker_count: Optional[int] = None,
) -> List[PreprocessWorker]:
    allowed = {name.strip().lower() for name in dataset_names} if dataset_names else None
    count = max(1, worker_count or _read_preprocess_worker_count())
    return [
        PreprocessWorker(cfg)
        for cfg in DATASETS
        if allowed is None or cfg.name in allowed
        for _ in range(count)
    ]
