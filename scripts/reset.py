#!/usr/bin/env python3
import asyncio
import logging
import sys
import os

# Ensure imports work
sys.path.append(os.getcwd())
sys.path.append(os.path.join(os.getcwd(), 'api'))

from lib.env import GlobalConfig
from lib.db import execute

# Setup simple logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger('reset')

async def run_reset():
    logger.info("Starting RESET procedure...")
    logger.warning("This will DELETE all unready articles and reset OAI progress.")

    # 1. Cleaner Arxiv
    logger.info("Cleaning Arxiv...")

    # Delete unready articles
    logger.info("Deleting stage=0 (pending) and stage=-1 (failed) from ts_arxiv...")
    await execute("DELETE FROM ts_arxiv WHERE stage <= 0")

    # Reset OAI progress
    logger.info("Resetting ts_arxiv_oai_progress...")
    await execute("TRUNCATE TABLE ts_arxiv_oai_progress")

    # 2. Clean Medpub
    logger.info("Cleaning Medpub...")

    # Delete unready articles
    logger.info("Deleting stage=0 and stage=-1 from pubmed.ts_pubmed_articles...")
    await execute("DELETE FROM pubmed.ts_pubmed_articles WHERE stage <= 0")

    # Reset OAI progress
    logger.info("Resetting ts_medpub_oai_progress...")
    await execute("DELETE FROM ts_medpub_oai_progress")

    logger.info("✅ Reset complete. Run 'python -m hamster' to re-fetch.")

if __name__ == "__main__":
    confirm = input("Are you sure you want to DELETE unready data and progress? (type 'yes' to confirm): ")
    if confirm.strip().lower() == 'yes':
        asyncio.run(run_reset())
    else:
        print("Operation cancelled.")
