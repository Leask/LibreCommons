"""API service package."""

import logging

from lib.db import clean_db, init_db
from api.session import init_session_schema


logger = logging.getLogger(__name__)


async def init():
    logger.info('Initializing PostgreSQL connection pools...')
    await init_db()
    logger.info('Ensuring API session schema...')
    await init_session_schema()
    logger.info('Shared resources ready.')


async def clean():
    logger.info('Shutting down shared resources...')
    await clean_db()


__all__ = [
    'init',
    'clean',
]
