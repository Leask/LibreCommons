from .handler import *
from ._wiki import *
from ._arxiv import *
from ._pubmed import *
from ._root import *
from ._image import *
from .db import get_pool, clean as clean_db
from .handler import init_nltk
from .session import get_session, get_chat_history


def init():
    # Initialize shared resources (DB pool, NLTK, etc.)
    init_nltk()
    get_pool()


def clean():
    clean_db()


__all__ = [
    "init",
    "clean",
    "get_session",
    "get_chat_history",
    "query_pubmed",
    "QueryConfigurationPubMed",
    "get_article_info_by_id",
    "PubMedAgentExecutor",
    "RootAgentExecutor",
]
