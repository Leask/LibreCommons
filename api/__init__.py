"""API service package."""

from lib.db import clean_db, init_db


async def init():
    print('> Initializing PostgreSQL connection pools...', flush=True)
    await init_db()
    print('> Shared resources ready.', flush=True)


async def clean():
    print('> Shutting down shared resources...', flush=True)
    await clean_db()


__all__ = [
    'init',
    'clean',
]
