#!/usr/bin/env python3
import asyncio
import logging
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.db import execute

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger('reset')

async def run_reset():
    logger.info('Starting RESET procedure...')
    logger.warning(
        'This will DELETE all unready articles and reset OAI progress.'
    )

    # 1. Cleaner Arxiv
    logger.info('Cleaning Arxiv...')

    # Delete unready articles
    logger.info(
        'Deleting stage=0 (pending) and stage=-1 (failed) from arxiv...'
    )
    await execute("DELETE FROM arxiv WHERE stage <= 0")

    logger.info('Cleaning PubMed...')

    logger.info('Deleting stage=0 and stage=-1 from pubmed.ts_pubmed_articles...')
    await execute("DELETE FROM pubmed.ts_pubmed_articles WHERE stage <= 0")

    logger.info('Resetting OAI progress...')
    await execute(
        "DELETE FROM oai_progress WHERE dataset IN ('arxiv', 'pubmed')"
    )

    logger.info("Reset complete. Run 'python -m hamster' to re-fetch.")

if __name__ == "__main__":
    confirm = input(
        'Are you sure you want to DELETE unready data and progress? '
        "(type 'yes' to confirm): "
    )
    if confirm.strip().lower() == 'yes':
        asyncio.run(run_reset())
    else:
        print('Operation cancelled.')
