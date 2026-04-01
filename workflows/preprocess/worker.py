
import logging
import time
import os
import asyncio
import sys
from dataclasses import dataclass
# Ensure imports from root are possible
sys.path.append(os.getcwd())

from typing import List, Optional, Dict
from lib.psql import execute, query
from workflows.preprocess.preprocess import get_document_ready

logger = logging.getLogger(__name__)

@dataclass
class DatasetConfig:
    name: str
    table_name: str
    pk_field: str
    id_prefix: str

DATASETS = [
    DatasetConfig(
        name='arxiv',
        table_name='ts_arxiv',
        pk_field='id',
        id_prefix='arxiv:id'
    ),
    DatasetConfig(
        name='pubmed',
        table_name='pubmed.ts_pubmed_articles',
        pk_field='article_id',
        id_prefix='pubmed:id'
    )
]

class PreprocessWorker:
    batch_size = 100
    sleep_seconds = 1
    document_sleep_seconds = 3

    def __init__(self, config: DatasetConfig):
        self.config = config

    def get_unprocessed(self) -> List[dict]:
        sql = (
            f"SELECT {self.config.pk_field} as id FROM {self.config.table_name} "
            "WHERE stage = 0 "
            f"ORDER BY {self.config.pk_field} DESC LIMIT %s"
        )
        items = query(sql, (self.batch_size,))
        return items

    def run_cycle(self, sleep: bool = True) -> Optional[Dict]:
        items = self.get_unprocessed()
        if not items:
            return None

        stats = {'processed': 0, 'success': 0, 'errors': 0}

        for index, item in enumerate(items):
            stats['processed'] += 1
            pk_val = item['id']
            try:
                # Construct document_id
                document_id = f"{self.config.id_prefix}:{pk_val}"

                # Run the async get_document_ready logic
                asyncio.run(get_document_ready(document_id))

                # Mark as success (stage = 1)
                execute(f"UPDATE {self.config.table_name} SET stage = 1 WHERE {self.config.pk_field} = %s", (pk_val,))

                stats['success'] += 1
                logger.info(f"Successfully processed {document_id}")
            except Exception as e:
                logger.error(f"Error processing item {pk_val} in {self.config.name}: {e}", exc_info=True)
                stats['errors'] += 1
                # Mark as failure (stage = -1)
                execute(f"UPDATE {self.config.table_name} SET stage = -1 WHERE {self.config.pk_field} = %s", (pk_val,))
            if index < len(items) - 1:
                time.sleep(self.document_sleep_seconds)

        logger.info(f"Cycle finished ({self.config.name}): {stats}")
        return {'stats': stats}

def run():
    workers = [PreprocessWorker(cfg) for cfg in DATASETS]
    logger.info(f"Starting PreprocessWorkers for: {[w.config.name for w in workers]}")
    while True:
        any_work = False
        for worker in workers:
            try:
                result = worker.run_cycle(sleep=False)
                if result:
                    any_work = True
            except Exception as e:
                logger.error(f"Critical error in worker loop for {worker.config.name}: {e}", exc_info=True)
                # Brief sleep on error to avoid tight loop spewing logs
                time.sleep(1)

        if not any_work:
            # Sleep if no work found in any dataset
            time.sleep(1)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run()
