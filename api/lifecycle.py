"""Shared API resource lifecycle helpers."""

import logging
import os

from api.session import init_session_schema
from lib.db import clean_db, init_db


logger = logging.getLogger(__name__)


async def init() -> None:
    logger.info('Initializing PostgreSQL connection pools...')
    await init_db(application_name=f'api@{os.getpid()}')
    logger.info('Ensuring API session schema...')
    await init_session_schema()
    logger.info('Shared resources ready.')


async def clean() -> None:
    logger.info('Shutting down shared resources...')
    await clean_db()


__all__ = ['clean', 'init']
