import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional

from lib.db import execute, query
from lib.schema import table_name
from lib.stage import (
    DOCUMENT_STAGE_EMBEDDED,
    DOCUMENT_STAGE_FAILED,
    DOCUMENT_STAGE_FETCHED,
    DOCUMENT_STAGE_PARSED,
)


logger = logging.getLogger(__name__)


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
        id_template='pubmed:PMC{id}',
    ),
]


class PreprocessWorker:
    batch_size = 100
    sleep_seconds = 3

    def __init__(
        self,
        config: DatasetConfig,
        *,
        process_document: Optional[Callable[[str], Awaitable[Any]]] = None,
        query_fn: Callable[..., List[dict]] = query,
        execute_fn: Callable[..., Any] = execute,
    ) -> None:
        self.config = config
        self.process_document = process_document
        self.query_fn = query_fn
        self.execute_fn = execute_fn
        self.dataset_name = config.name

    async def get_unprocessed(self) -> List[dict]:
        sql = (
            f'SELECT {self.config.pk_field} as id, stage '
            f'FROM {self.config.table_name} '
            f'WHERE stage IN ({DOCUMENT_STAGE_FETCHED}, '
            f'{DOCUMENT_STAGE_PARSED}) '
            f'ORDER BY {self.config.pk_field} DESC LIMIT %s'
        )
        return await self.query_fn(sql, (self.batch_size,))

    async def mark_success(self, pk_val: Any) -> None:
        rows = await self.execute_fn(
            f'UPDATE {self.config.table_name} '
            f'SET stage = {DOCUMENT_STAGE_EMBEDDED} '
            f'WHERE {self.config.pk_field} = %s '
            f'AND stage >= {DOCUMENT_STAGE_PARSED} '
            f'AND vector IS NOT NULL '
            f'RETURNING {self.config.pk_field}',
            (pk_val,),
        )
        if not rows:
            raise RuntimeError(
                f'{self.config.name}:{pk_val} cannot transition to '
                f'stage {DOCUMENT_STAGE_EMBEDDED}: parsed stage and '
                f'non-empty vector are required'
            )

    async def mark_failure(self, pk_val: Any) -> None:
        await self.execute_fn(
            f'UPDATE {self.config.table_name} '
            f'SET stage = {DOCUMENT_STAGE_FAILED} '
            f'WHERE {self.config.pk_field} = %s '
            f'AND stage = {DOCUMENT_STAGE_FETCHED} '
            f'RETURNING {self.config.pk_field}',
            (pk_val,),
        )

    async def process_item(self, pk_val: Any) -> None:
        document_id = self.config.id_template.format(id=pk_val)
        processor = self.process_document or self.default_process_document
        await processor(document_id)

    @staticmethod
    async def default_process_document(document_id: str) -> Any:
        from hamster.postprocess import get_document_ready

        return await get_document_ready(document_id)

    async def run_cycle(self, sleep: bool = True) -> Optional[Dict[str, Any]]:
        items = await self.get_unprocessed()
        if not items:
            return None

        stats = {'processed': 0, 'success': 0, 'errors': 0}

        for index, item in enumerate(items):
            stats['processed'] += 1
            pk_val = item['id']
            try:
                await self.process_item(pk_val)
                await self.mark_success(pk_val)
                stats['success'] += 1
                logger.info(
                    'Successfully processed %s:%s',
                    self.config.name,
                    pk_val,
                )
            except Exception as exc:
                logger.error(
                    'Error processing item %s in %s: %s',
                    pk_val,
                    self.config.name,
                    exc,
                    exc_info=True,
                )
                await self.mark_failure(pk_val)
                stats['errors'] += 1
            if sleep and index < len(items) - 1:
                await asyncio.sleep(self.sleep_seconds)

        logger.info('Cycle finished (%s): %s', self.config.name, stats)
        return {
            'dataset': self.config.name,
            'stats': stats,
            'operations': [],
            'active': bool(stats['processed']),
        }


def build_default_preprocessors() -> List[PreprocessWorker]:
    return [PreprocessWorker(cfg) for cfg in DATASETS]
