
import logging
import time
import os
import tempfile
import asyncio
import sys
# Ensure imports from root are possible
sys.path.append(os.getcwd())

from typing import List, Optional, Dict
from lib.dataset import init
from lib.s3 import download_file
from services.api.lib.models import ocr
from workflows.embedding.extract_sections import extract_key_sections

logger = logging.getLogger(__name__)

class ArxivSectionExtractor:
    dataset_name = 'arxiv'
    batch_size = 10
    sleep_seconds = 5

    def __init__(self):
        self.ds = init(self.dataset_name)

    def get_unprocessed(self) -> List[dict]:
        # Fetch items with PDF (origin_storage_id) but no section in ts_arxiv_sections
        query = (
            f"SELECT t.* FROM {self.ds.get_table_name()} t "
            "LEFT JOIN ts_arxiv_sections s ON t.id = s.id "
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

        stats = {'processed': 0, 'success': 0, 'skipped': 0, 'errors': 0}

        for item in items:
            stats['processed'] += 1
            try:
                self.process_item(item)
                stats['success'] += 1
            except Exception as e:
                logger.error(f"Error processing item {item.get('id')}: {e}")
                stats['errors'] += 1

        logger.info(f"Cycle finished: {stats}")
        if sleep:
            time.sleep(self.sleep_seconds)
        return {'stats': stats}

    def process_item(self, item: dict):
        s3_key = item['origin_storage_id']
        paper_id = item.get('paper_id')
        logger.info(f"Processing paper {paper_id} (ID: {item['id']})")

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = os.path.join(tmpdir, f"{paper_id}.pdf")
            try:
                download_file(s3_key, filename=pdf_path)
            except Exception as e:
                logger.error(f"Failed to download PDF for {paper_id}: {e}")
                # If download fails, maybe skip or mark error?
                # We can't update status easily without a status column logic change, so just logging for now
                raise e

            # Convert PDF to Markdown using OCR
            try:
                # ocr returns markdown string if text_only=True
                markdown_text = asyncio.run(ocr(pdf_path, text_only=True))
            except Exception as e:
                logger.error(f"OCR failed for {paper_id}: {e}")
                markdown_text = None

            if not markdown_text:
                logger.warning(f"OCR returned no text for {paper_id}")
                return

            # Extract Sections
            sections = extract_key_sections(markdown_text)

            # Update DB
            update_data = {
                'introduction': sections['introduction'],
                'conclusion': sections['conclusion']
            }
            # Only update if we found something? Or should we update even if None to avoid re-processing?
            # If we don't update, we will loop forever on this item.
            # So we MUST update even if None.
            # However, extract_sections returns None if not found.
            # If we write None to DB, 'introduction' is still NULL, so it will loop forever.
            # We need a way to mark as processed.
            # If Not found, we can write empty string "" instead of None, or handle "NOT FOUND".

            if update_data['introduction'] is None:
                update_data['introduction'] = "" # Mark as processed but empty
            if update_data['conclusion'] is None:
                update_data['conclusion'] = ""

            # Insert into separate sections table
            insert_sql = """
                INSERT INTO ts_arxiv_sections (id, introduction, conclusion)
                VALUES (%s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    introduction = EXCLUDED.introduction,
                    conclusion = EXCLUDED.conclusion;
            """
            self.ds.query(insert_sql, (item['id'], update_data['introduction'], update_data['conclusion']))
            logger.info(f"Updated paper {paper_id} with sections.")

def run():
    worker = ArxivSectionExtractor()
    while True:
        worker.run_cycle()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run()
