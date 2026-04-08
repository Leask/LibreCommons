import os
from typing import Mapping, Sequence


DEFAULT_BM25_BACKEND = 'psql_bm25s'
SUPPORTED_BM25_BACKENDS = {
    'psql_bm25s',
}
DEFAULT_BM25_CANDIDATE_MULTIPLIER = int(
    os.getenv('BM25_CANDIDATE_MULTIPLIER', '5')
)
BM25_QUERY_LOWERCASE = True
BM25_QUERY_STEM_ENGLISH = False
BM25_QUERY_FOLD_DIACRITICS = True


def get_bm25_backend() -> str:
    backend = os.getenv('BM25_BACKEND', DEFAULT_BM25_BACKEND)
    backend = (backend or DEFAULT_BM25_BACKEND).strip().lower()
    if backend not in SUPPORTED_BM25_BACKENDS:
        raise ValueError(
            'Unsupported BM25 backend '
            f'{backend!r}. Expected one of: '
            f'{sorted(SUPPORTED_BM25_BACKENDS)!r}'
        )
    return backend


def require_psql_bm25s_backend() -> None:
    backend = get_bm25_backend()
    if backend != 'psql_bm25s':
        raise NotImplementedError(
            'api now requires the psql_bm25s backend. '
            f'Current backend {backend!r} is not supported on the '
            'performance branch.'
        )


def normalize_keywords(keywords: Sequence[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for keyword in keywords:
        if not isinstance(keyword, str):
            continue
        text = keyword.strip()
        if not text:
            continue
        if text not in seen:
            seen.add(text)
            normalized.append(text)
    return normalized


def escape_query_term(term: str) -> str:
    if not isinstance(term, str):
        return str(term)
    return term.replace('\\', '\\\\').replace('"', '\\"')


def build_phrase_query(term: str) -> str:
    require_psql_bm25s_backend()
    escaped = escape_query_term(' '.join((term or '').split()))
    if not escaped:
        return ''
    return escaped


def build_keyword_query(
    keywords: Sequence[str],
    *,
    base_weight: float,
) -> str:
    del base_weight
    require_psql_bm25s_backend()
    phrases = [
        build_phrase_query(keyword)
        for keyword in normalize_keywords(keywords)
    ]
    phrases = [phrase for phrase in phrases if phrase]
    return ' OR '.join(phrases)


def build_multi_field_query(
    keywords: Sequence[str],
    field_weights: Mapping[str, float],
) -> str:
    del field_weights
    return build_keyword_query(keywords, base_weight=1.0)


def bm25_candidate_k(final_k: int, *, multiplier: int | None = None) -> int:
    require_psql_bm25s_backend()
    target = max(int(final_k or 0), 1)
    factor = multiplier or DEFAULT_BM25_CANDIDATE_MULTIPLIER
    return max(target, target * factor)
