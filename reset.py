#!/usr/bin/env python3
import logging
import sys
import os

# Ensure imports work
sys.path.append(os.getcwd())
sys.path.append(os.path.join(os.getcwd(), 'services/api'))

from lib.config import GlobalConfig
from lib.psql import execute

# Setup simple logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger('reset')

def run_reset():
    logger.info("Starting RESET procedure...")
    logger.warning("This will DELETE all unready articles and reset OAI progress.")

    # 1. Cleaner Arxiv
    logger.info("Cleaning Arxiv...")

    # Delete unready articles
    logger.info("Deleting unready records from ts_arxiv...")
    execute("DELETE FROM ts_arxiv WHERE ready = FALSE")

    # Reset OAI progress
    logger.info("Resetting ts_arxiv_oai_progress...")
    execute("TRUNCATE TABLE ts_arxiv_oai_progress")

    # 2. Clean Medpub
    logger.info("Cleaning Medpub...")

    # Delete unready articles
    logger.info("Deleting unready records from pubmed.ts_pubmed_articles...")
    execute("DELETE FROM pubmed.ts_pubmed_articles WHERE ready = FALSE")

    # Reset OAI progress
    logger.info("Resetting ts_medpub_oai_progress...")
    execute("DELETE FROM ts_medpub_oai_progress")

    logger.info("✅ Reset complete. Run 'python . -w feed' to re-fetch.")

if __name__ == "__main__":
    confirm = input("Are you sure you want to DELETE unready data and progress? (type 'yes' to confirm): ")
    if confirm.strip().lower() == 'yes':
        run_reset()
    else:
        print("Operation cancelled.")


# todo: run this production!
# CREATE INDEX IF NOT EXISTS idx_ts_pubmed_article_fs_map_pmcid ON pubmed.ts_pubmed_article_fs_map(pmcid)
