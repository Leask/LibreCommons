from .handler import *
from ._wiki import *
from ._arxiv import *
from ._pubmed import *
from .unified import (
    get_arxiv_meta_by_paper_id_or_hash,
    get_pubmed_article_by_id,
    get_meta_by_unified_id,
    get_knowledge_cutoff_date,
)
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
    "get_arxiv_meta_by_paper_id_or_hash",
    "get_pubmed_article_by_id",
    "get_meta_by_unified_id",
    "get_knowledge_cutoff_date",
    "query_pubmed",
    "QueryConfigurationPubMed",
    "get_article_info_by_id",
    "PubMedAgentExecutor",
]
