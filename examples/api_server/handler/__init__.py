from .handler import *
from ._wiki import *
from ._arxiv import *
from ._image import *
from .db import get_pool, clean as clean_db
from .handler import init_nltk


async def init():
    # Initialize shared resources (DB pool, NLTK, etc.)
    init_nltk()
    await get_pool()


async def clean():
    await clean_db()


__all__ = [
    "init",
    "clean",
]
