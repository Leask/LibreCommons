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
OAI_TABLE = table_name('sys_oai')

async def run_reset():
    logger.info('Starting RESET procedure...')
    logger.warning(
        'This will reset OAI progress. Document rows are no longer deleted '
        'by stage.'
    )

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
        'Are you sure you want to reset OAI progress? '
        "(type 'yes' to confirm): "
    )
    if confirm.strip().lower() == 'yes':
        asyncio.run(run_reset())
    else:
        print('Operation cancelled.')
