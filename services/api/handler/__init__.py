from .db import get_pool, clean_db
from .shared import init_nltk


def init():
    # Initialize shared resources (DB pool, NLTK, etc.)
    init_nltk()
    get_pool()


def clean():
    clean_db()


__all__ = [
    "init",
    "clean",
]
