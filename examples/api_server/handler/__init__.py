from .unified import (
    get_meta_by_id,
    get_markdown_by_id,
    get_knowledge_cutoff_date,
    UnifiedAgentExecutor,
)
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
    "get_meta_by_id",
    "get_markdown_by_id",
    "get_knowledge_cutoff_date",
    "UnifiedAgentExecutor",
]
