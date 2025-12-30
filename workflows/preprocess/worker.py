
import logging
import time
import os
import asyncio
import sys
# Ensure imports from root are possible
sys.path.append(os.getcwd())

from typing import List, Optional, Dict
from lib.dataset import init
from workflows.preprocess.preprocess import get_document_ready

logger = logging.getLogger(__name__)

class PreprocessWorker:
    dataset_name = 'arxiv'
    batch_size = 10
    sleep_seconds = 5

    def __init__(self):
        self.ds = init(self.dataset_name)

    def get_unprocessed(self) -> List[dict]:
        # Fetch items with PDF (origin_storage_id) but no section in ts_arxiv_embed_abstract_srv
        # This matches the logic: if sections are extracted, it's processed (or skipped/failed but handled).
        query = (
            f"SELECT t.* FROM {self.ds.get_table_name()} t "
            "LEFT JOIN ts_arxiv_embed_abstract_srv s ON t.id = s.id "
            "WHERE t.origin_storage_id IS NOT NULL AND t.origin_storage_id != '' "
            "AND s.id IS NULL "
            "ORDER BY t.id DESC LIMIT %s"
        )
        return self.ds.query(query, (self.batch_size,))

    def run_cycle(self, sleep: bool = True) -> Optional[Dict]:
        items = self.get_unprocessed()
        if not items:
            if sleep:
                time.sleep(self.sleep_seconds)
            return None

        stats = {'processed': 0, 'success': 0, 'errors': 0}

        for item in items:
            stats['processed'] += 1
            try:
                # Construct document_id: arxiv:id:<pk>
                # Using numeric ID as this is what get_document_ready expects for upserting to ts_arxiv_sections (id matches ts_arxiv.id)
                document_id = f"arxiv:id:{item['id']}"

                # Run the async get_document_ready logic
                asyncio.run(get_document_ready(document_id))

                stats['success'] += 1
                logger.info(f"Successfully processed {document_id}")
            except Exception as e:
                logger.error(f"Error processing item {item.get('id')}: {e}")
                stats['errors'] += 1

        logger.info(f"Cycle finished: {stats}")
        if sleep:
            time.sleep(self.sleep_seconds)
        return {'stats': stats}

def run():
    worker = PreprocessWorker()
    while True:
        worker.run_cycle()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run()
