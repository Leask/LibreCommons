import contextlib
import io
import logging
import os
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional


logger = logging.getLogger(__name__)
_state_lock = threading.Lock()
MAX_RERANK_INPUT_LEN = 50
MIN_RERANK_INPUT_LEN = 20
RERANK_FACTOR = 2.0
_discoveryengine: Any = None
_GOOGLE_IMPORT_NOISE_PREFIX = 'An error occurred: '


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)


@dataclass
class _RerankerState:
    google_rank_client: Any = None
    google_ranking_config_path: Optional[str] = None
    initialized: bool = False


_STATE = _RerankerState()


def reranker_startup_required() -> bool:
    value = (os.getenv('GOOGLE_RERANK_REQUIRED') or 'true').strip().lower()
    return value not in {'0', 'false', 'no', 'off'}


def _get_discoveryengine():
    global _discoveryengine
    if _discoveryengine is not None:
        return _discoveryengine

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        from google.cloud import discoveryengine_v1 as discoveryengine

    for line in output.getvalue().splitlines():
        if line.startswith(_GOOGLE_IMPORT_NOISE_PREFIX):
            logger.debug('Suppressed Google SDK import noise: %s', line)
        elif line.strip():
            logger.warning('Google SDK import output: %s', line)

    _discoveryengine = discoveryengine
    return discoveryengine


def _validate_reranker_environment() -> None:
    project_id = (os.getenv('GOOGLE_RERANK_PROJECT_ID') or '').strip()
    if not project_id:
        raise EnvironmentError(
            'GOOGLE_RERANK_PROJECT_ID environment variable is required.'
        )
    credentials_path = (
        os.getenv('GOOGLE_APPLICATION_CREDENTIALS') or ''
    ).strip()
    if not credentials_path:
        raise EnvironmentError(
            'GOOGLE_APPLICATION_CREDENTIALS environment variable is required.'
        )
    path = Path(credentials_path).expanduser()
    if not path.is_file():
        raise EnvironmentError(
            'GOOGLE_APPLICATION_CREDENTIALS must point to an existing file.'
        )


def _ensure_initialized() -> None:
    if _STATE.initialized:
        return
    with _state_lock:
        if _STATE.initialized:
            return
        _init_google_rerank_client()
        _STATE.initialized = True


def _init_google_rerank_client() -> None:
    discoveryengine = _get_discoveryengine()
    project_id = os.getenv('GOOGLE_RERANK_PROJECT_ID')
    location = os.getenv('GOOGLE_RERANK_LOCATION', 'global')
    ranking_config = os.getenv(
        'GOOGLE_RERANK_CONFIG_ID',
        'default_ranking_config',
    )
    client_options = None
    if location and location != 'global':
        client_options = {
            'api_endpoint': f'{location}-discoveryengine.googleapis.com',
        }
    if client_options:
        client = discoveryengine.RankServiceClient(
            client_options=client_options
        )
    else:
        client = discoveryengine.RankServiceClient()
    _STATE.google_rank_client = client
    _STATE.google_ranking_config_path = client.ranking_config_path(
        project=project_id,
        location=location,
        ranking_config=ranking_config,
    )


def ensure_reranker_ready() -> None:
    _validate_reranker_environment()
    _ensure_initialized()


def get_rerank_input_limit(final_k: int) -> int:
    target = max(1, int(final_k or 0))
    expanded = max(
        MIN_RERANK_INPUT_LEN,
        int(target * RERANK_FACTOR),
    )
    return min(MAX_RERANK_INPUT_LEN, expanded)


async def rerank_documents(
    query: str,
    documents: Sequence[str],
    top_n: Optional[int] = None,
) -> List[float]:
    _ensure_initialized()
    discoveryengine = _get_discoveryengine()
    client = _STATE.google_rank_client
    config_path = _STATE.google_ranking_config_path
    if client is None or config_path is None:
        raise RuntimeError('Google rerank client not initialized.')
    records = [
        discoveryengine.RankingRecord(id=str(idx), content=str(doc))
        for idx, doc in enumerate(documents)
    ]
    request_kwargs = {
        'ranking_config': config_path,
        'query': query,
        'records': records,
    }
    if top_n:
        request_kwargs['top_n'] = min(int(top_n), len(records))
    model_override = os.getenv(
        'GOOGLE_RERANK_MODEL',
        'semantic-ranker-default@latest',
    ).strip()
    if model_override.lower() != 'none' and model_override:
        request_kwargs['model'] = model_override
    request = discoveryengine.RankRequest(**request_kwargs)
    response = client.rank(request=request)
    scores = [0.0] * len(documents)
    for record in getattr(response, 'records', []):
        try:
            idx = int(record.id)
        except (TypeError, ValueError):
            continue
        if 0 <= idx < len(scores):
            relevance = getattr(record, 'relevance', None)
            if relevance is None:
                relevance = getattr(record, 'score', None)
            if relevance is None:
                relevance = getattr(record, 'relevance_score', None)
            scores[idx] = float(relevance) if relevance is not None else 0.0
    return scores


async def rerank(query: str, documents: Sequence[str]) -> List[float]:
    try:
        return await rerank_documents(query, documents)
    except Exception as exc:
        print('Error:', exc)
        return [0.0] * len(documents)


__all__ = [
    'MAX_RERANK_INPUT_LEN',
    'MIN_RERANK_INPUT_LEN',
    'RERANK_FACTOR',
    'ensure_reranker_ready',
    'get_rerank_input_limit',
    'rerank',
    'rerank_documents',
    'reranker_startup_required',
]
