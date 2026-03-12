from .db import get_pool, clean_db
from .shared import init_nltk


def init():
    # Initialize shared resources (DB pool, NLTK, etc.)
    print('> Initializing NLTK resources...', flush=True)
    init_nltk()
    print('> Initializing PostgreSQL connection pool...', flush=True)
    get_pool()
    print('> Shared resources ready.', flush=True)


def clean():
    print('> Shutting down shared resources...', flush=True)
    clean_db()


__all__ = [
    "init",
    "clean",
]
