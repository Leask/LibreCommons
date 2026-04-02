import os
from typing import Mapping, Sequence


DEFAULT_BM25_BACKEND = 'paradedb'
SUPPORTED_BM25_BACKENDS = {
    'paradedb',
    'psql_bm25s',
}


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


def _require_paradedb_backend() -> None:
    backend = get_bm25_backend()
    if backend != 'paradedb':
        raise NotImplementedError(
            'BM25 backend migration is incomplete. '
            f'Current backend {backend!r} is not yet implemented in '
            'services/api query builders.'
        )


def escape_bm25_term(term: str) -> str:
    if not isinstance(term, str):
        return term
    return term.replace("'", r"\'")


def build_phrase_query(term: str) -> str:
    _require_paradedb_backend()
    escaped = escape_bm25_term(term or '')
    if not escaped:
        return ''
    return f'"{escaped}"'


def build_weighted_keyword_terms(
    keywords: Sequence[str],
    *,
    base_weight: float,
    field_name: str | None = None,
) -> list[str]:
    _require_paradedb_backend()
    normalized = []
    for keyword in keywords:
        if not isinstance(keyword, str):
            continue
        text = keyword.strip()
        if text:
            normalized.append(text)
    if not normalized:
        return []

    max_index = len(normalized) - 1
    field_prefix = f'{field_name}:' if field_name else ''
    weighted_terms: list[str] = []
    for idx, keyword in enumerate(normalized):
        boost = round((1 + (max_index - idx) / 10) * base_weight, 2)
        weighted_terms.append(
            f'{field_prefix}"{escape_bm25_term(keyword)}"^{boost}'
        )
    return weighted_terms


def build_multi_field_query(
    keywords: Sequence[str],
    field_weights: Mapping[str, float],
) -> str:
    _require_paradedb_backend()
    parts: list[str] = []
    for field_name, weight in field_weights.items():
        if not weight:
            continue
        parts.extend(
            build_weighted_keyword_terms(
                keywords,
                base_weight=weight,
                field_name=field_name,
            )
        )
    return ' '.join(parts)


def build_keyword_query(
    keywords: Sequence[str],
    *,
    base_weight: float,
) -> str:
    _require_paradedb_backend()
    return ' '.join(
        build_weighted_keyword_terms(
            keywords,
            base_weight=base_weight,
        )
    )


def bm25_score_sql(row_id_sql: str) -> str:
    _require_paradedb_backend()
    return f'paradedb.score({row_id_sql})'


def bm25_match_sql(column_sql: str, placeholder: str = '%s') -> str:
    _require_paradedb_backend()
    return f'{column_sql} @@@ {placeholder}'

