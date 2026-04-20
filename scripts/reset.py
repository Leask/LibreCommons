#!/usr/bin/env python3
import asyncio
import logging
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.db import execute
from lib.schema import table_name

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger('reset')
ARXIV_TABLE = table_name('data_arxiv')
PUBMED_TABLE = table_name('data_pubmed')
OAI_TABLE = table_name('sys_oai')

async def run_reset():
    logger.info('Starting RESET procedure...')
    logger.warning(
        'This will DELETE all unready articles and reset OAI progress.'
    )

    # 1. Cleaner Arxiv
    logger.info('Cleaning Arxiv...')

    # Delete unready articles
    logger.info(
        'Deleting stage=0 (pending) and stage=-1 (failed) '
        'from %s...',
        ARXIV_TABLE,
    )
    await execute(f'DELETE FROM {ARXIV_TABLE} WHERE stage <= 0')

    logger.info('Cleaning PubMed...')

    logger.info('Deleting stage=0 and stage=-1 from %s...', PUBMED_TABLE)
    await execute(f'DELETE FROM {PUBMED_TABLE} WHERE stage <= 0')

    logger.info('Resetting OAI progress...')
    await execute(
        f"""
        DELETE FROM {OAI_TABLE}
        WHERE worker IN (
            'arxiv',
            'pubmed',
            'pubmed_pmc',
            'pubmed_pmc_fm'
        )
        """.strip()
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
