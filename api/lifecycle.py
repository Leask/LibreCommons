"""Shared API resource lifecycle helpers."""

import logging
import os

from api.session import init_session_schema
from api.auth.api_keys import ensure_api_key_storage
from api.auth.usage import ensure_usage_storage
from lib.db import clean_db, init_db, prewarm_vector_indexes
from lib.embedding import close_tei_client
from lib.reranker import ensure_reranker_ready, reranker_startup_required
from lib.retrieval import ensure_query_cache_storage
from lib.upstream import initialize_upstream_egress_identity


logger = logging.getLogger(__name__)


async def init() -> None:
    if reranker_startup_required():
        logger.info('Validating reranker configuration...')
        ensure_reranker_ready()
    else:
        logger.info('Skipping reranker startup validation.')
    logger.info('Initializing upstream egress identity...')
    await initialize_upstream_egress_identity()
    logger.info('Initializing PostgreSQL connection pools...')
    await init_db(application_name=f'api@{os.getpid()}')
    logger.info('Prewarming vector indexes...')
    await prewarm_vector_indexes()
    logger.info('Ensuring API session schema...')
    await init_session_schema()
    logger.info('Ensuring API key storage...')
    await ensure_api_key_storage()
    logger.info('Ensuring usage storage...')
    await ensure_usage_storage()
    logger.info('Ensuring query cache storage...')
    await ensure_query_cache_storage()
    logger.info('Shared resources ready.')


async def clean() -> None:
    logger.info('Shutting down shared resources...')
    await close_tei_client()
    await clean_db()


__all__ = ['clean', 'init']
