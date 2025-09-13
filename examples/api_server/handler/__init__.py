from .handler import *
from ._wiki import *
from ._arxiv import *
from ._image import *
from .db import get_pool, clean as clean_db
from .handler import init_nltk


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
