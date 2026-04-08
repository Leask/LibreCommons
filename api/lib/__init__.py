from lib.retrieval.db import clean_db_async, init_db
from lib.retrieval.shared import init_nltk


async def init():
    print('> Initializing NLTK resources...', flush=True)
    init_nltk()
    print('> Initializing PostgreSQL connection pools...', flush=True)
    await init_db()
    print('> Shared resources ready.', flush=True)


async def clean():
    print('> Shutting down shared resources...', flush=True)
    await clean_db_async()


__all__ = [
    'init',
    'clean',
]
