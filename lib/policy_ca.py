import asyncio
import calendar
import json
import logging
import os
from datetime import date
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict

from lib.bm25_backend import (
    bm25_candidate_k,
    build_keyword_query,
    build_phrase_query,
    BM25_QUERY_FOLD_DIACRITICS,
    BM25_QUERY_LOWERCASE,
    BM25_QUERY_STEM_ENGLISH,
)
from lib.db import SUB_QUERY_COUNT, execute_query
from lib.ai import (
    DEFAULT_EMBEDDING_MODEL,
    refine_query,
    rerank,
    text_encode,
)
from lib.retrieval import (
    DEFAULT_RESULTS,
    MAX_DISTANCE,
    MAX_RERANK_INPUT_LEN,
    MAX_RESULTS,
    MAX_SUBQUERY_COUNT,
    RERANK_FACTOR,
    get_public_base_url,
    pack_resp_for_agent,
    parse_identifier,
    perform_bm25_search as _perform_bm25_search,
    perform_embedding_search as _perform_embedding_search,
    query_cache_async,
    upsert_cache_async,
)

DEFAULT_POLICY_CA_SCHEMA = 'sage_us_ca'
POLICY_CA_SCHEMA = os.getenv(
    'POLICY_CA_SCHEMA',
    DEFAULT_POLICY_CA_SCHEMA,
).strip() or DEFAULT_POLICY_CA_SCHEMA


def policy_ca_table(table_name: str) -> str:
    return f'{POLICY_CA_SCHEMA}.{table_name}'

POLICY_CA = 'policy_ca'
POLICY_CA_RETRIEVAL_COLUMN = 'embedding_256'
POLICY_CA_RETRIEVAL_TABLE = policy_ca_table('embedding')
POLICY_CA_CHUNK_TABLE = policy_ca_table('chunk')
POLICY_CA_DOC_TEXT_TABLE = policy_ca_table('doc_text')
POLICY_CA_DOC_VERSION_TABLE = policy_ca_table('doc_version')
POLICY_CA_DOC_WORK_TABLE = policy_ca_table('doc_work')
POLICY_CA_JURISDICTION_TABLE = policy_ca_table('jurisdiction')
POLICY_CA_ISSUING_BODY_TABLE = policy_ca_table('issuing_body')
POLICY_CA_SOURCE_TABLE = policy_ca_table('source')
POLICY_CA_CANONICAL_LOCATION_TABLE = policy_ca_table('canonical_location')
POLICY_CA_CHUNK_BM25_INDEX = f'{POLICY_CA_SCHEMA}.chunk_bm25_idx'

logger = logging.getLogger(__name__)


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)

DEFAULT_BM25_WEIGHT = 0.8
DEFAULT_VECTOR_WEIGHT = 0.2
DEFAULT_HYBRID_STRATEGY = 'rrf'
DEFAULT_HYBRID_RRF_K = 60
DEFAULT_MIN_CHARS = 0
DEFAULT_SNIPPET_CHARS = 280


def _normalize_strings(values: Optional[list[str]]) -> list[str]:
    if not values:
        return []
    seen: dict[str, bool] = {}
    for value in values:
        if not isinstance(value, str):
            continue
        text = value.strip()
        if text and text not in seen:
            seen[text] = True
    return list(seen.keys())


def _normalize_like(value: Optional[str]) -> Optional[str]:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _normalize_date(value: Any, *, is_end: bool) -> Optional[date]:
    if value in (None, ''):
        return None
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        if len(text) == 8:
            return date(
                int(text[0:4]),
                int(text[4:6]),
                int(text[6:8]),
            )
        if len(text) == 6:
            year = int(text[0:4])
            month = int(text[4:6])
            day = calendar.monthrange(year, month)[1] if is_end else 1
            return date(year, month, day)
        if len(text) == 4:
            year = int(text)
            return date(year, 12, 31) if is_end else date(year, 1, 1)
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f'Invalid date value {value!r}; expected YYYY, YYYYMM, '
            'YYYYMMDD, or YYYY-MM-DD'
        ) from exc


def _to_iso(value: Any) -> Optional[str]:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and value:
        return value
    return None


def _format_snippet(text: Optional[str], snippet_chars: int) -> str:
    content = (text or '').strip().replace('\n', ' ')
    if snippet_chars <= 0:
        return content
    snippet = content[:snippet_chars]
    if len(content) > snippet_chars:
        snippet += '...'
    return snippet


def _validate_retrieval_column(column: str) -> str:
    column = (column or '').strip().lower()
    if column != POLICY_CA_RETRIEVAL_COLUMN:
        raise ValueError(
            'policy_ca supports only embedding_256 as retrieval_column'
        )
    return column


def _build_filter_sql(
    source_slugs: Optional[list[str]] = None,
    source_slug_like: Optional[str] = None,
    instrument_types: Optional[list[str]] = None,
    bindingness: Optional[list[str]] = None,
    binding_scope: Optional[list[str]] = None,
    doc_status: Optional[list[str]] = None,
    jurisdiction_codes: Optional[list[str]] = None,
    issuing_body_ids: Optional[list[str]] = None,
    issuing_body_names: Optional[list[str]] = None,
    date_range_start: Optional[Any] = None,
    date_range_end: Optional[Any] = None,
    min_chars: int = DEFAULT_MIN_CHARS,
) -> tuple[str, list[Any]]:
    clauses: list[str] = [
        'COALESCE(c.content_chars, length(c.content)) >= %s',
    ]
    values: list[Any] = [min_chars]

    exact_source_slugs = _normalize_strings(source_slugs)
    if exact_source_slugs:
        clauses.append('c.source_slug = ANY(%s)')
        values.append(exact_source_slugs)

    slug_like = _normalize_like(source_slug_like)
    if slug_like:
        clauses.append('c.source_slug LIKE %s')
        values.append(slug_like)

    normalized_instrument_types = _normalize_strings(instrument_types)
    if normalized_instrument_types:
        clauses.append('dw.instrument::text = ANY(%s)')
        values.append(normalized_instrument_types)

    normalized_bindingness = _normalize_strings(bindingness)
    if normalized_bindingness:
        clauses.append('dw.binding::text = ANY(%s)')
        values.append(normalized_bindingness)

    normalized_binding_scope = _normalize_strings(binding_scope)
    if normalized_binding_scope:
        clauses.append('dw.binding_scope::text = ANY(%s)')
        values.append(normalized_binding_scope)

    normalized_doc_status = _normalize_strings(doc_status)
    if normalized_doc_status:
        clauses.append('dv.status::text = ANY(%s)')
        values.append(normalized_doc_status)

    normalized_jurisdiction_codes = _normalize_strings(jurisdiction_codes)
    if normalized_jurisdiction_codes:
        clauses.append('j.code = ANY(%s)')
        values.append(normalized_jurisdiction_codes)

    normalized_issuing_body_ids = _normalize_strings(issuing_body_ids)
    if normalized_issuing_body_ids:
        clauses.append('ib.id::text = ANY(%s)')
        values.append(normalized_issuing_body_ids)

    normalized_issuing_body_names = _normalize_strings(issuing_body_names)
    if normalized_issuing_body_names:
        clauses.append('ib.name = ANY(%s)')
        values.append(normalized_issuing_body_names)

    start_date = _normalize_date(date_range_start, is_end=False)
    end_date = _normalize_date(date_range_end, is_end=True)
    if start_date:
        clauses.append(
            'coalesce(dv.as_of_date, dv.effective_from, '
            'dv.published_at, dv.authored_at) >= %s'
        )
        values.append(start_date)
    if end_date:
        clauses.append(
            'coalesce(dv.as_of_date, dv.effective_from, '
            'dv.published_at, dv.authored_at) <= %s'
        )
        values.append(end_date)

    return ' AND '.join(clauses) if clauses else 'TRUE', values


def template_vector_search_policy_ca(
    table_name: str,
    vector: Any,
    retrieval_column: str = POLICY_CA_RETRIEVAL_COLUMN,
    source_slugs: Optional[list[str]] = None,
    source_slug_like: Optional[str] = None,
    instrument_types: Optional[list[str]] = None,
    bindingness: Optional[list[str]] = None,
    binding_scope: Optional[list[str]] = None,
    doc_status: Optional[list[str]] = None,
    jurisdiction_codes: Optional[list[str]] = None,
    issuing_body_ids: Optional[list[str]] = None,
    issuing_body_names: Optional[list[str]] = None,
    date_range_start: Optional[Any] = None,
    date_range_end: Optional[Any] = None,
    min_chars: int = DEFAULT_MIN_CHARS,
) -> tuple[str, tuple[Any, ...]]:
    del table_name
    retrieval_column = _validate_retrieval_column(retrieval_column)
    filter_sql, filter_values = _build_filter_sql(
        source_slugs=source_slugs,
        source_slug_like=source_slug_like,
        instrument_types=instrument_types,
        bindingness=bindingness,
        binding_scope=binding_scope,
        doc_status=doc_status,
        jurisdiction_codes=jurisdiction_codes,
        issuing_body_ids=issuing_body_ids,
        issuing_body_names=issuing_body_names,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        min_chars=min_chars,
    )
    vector_cast = '::vector::halfvec' if retrieval_column == 'embedding_256' else '::vector'
    distance_expr = f'e.{retrieval_column} <-> %s{vector_cast}'
    sql = f"""
        SELECT c.id::text AS chunk_id,
               c.doc_text_id::text AS doc_text_id,
               c.source_slug,
               c.content,
               COALESCE(c.content_chars, length(c.content)) AS content_chars,
               {distance_expr} AS retrieval_distance,
               dv.id::text AS doc_version_id,
               dw.id::text AS doc_work_id,
               dw.title AS doc_title,
               dw.instrument::text AS instrument,
               dw.binding::text AS bindingness,
               dw.binding_scope::text AS binding_scope,
               dw.canonical_citation,
               dw.canonical_key,
               j.code AS jurisdiction_code,
               j.name AS jurisdiction_name,
               ib.id::text AS issuing_body_id,
               ib.name AS issuing_body,
               dv.status::text AS doc_status,
               dv.kind::text AS version_kind,
               dv.authored_at,
               dv.published_at,
               dv.effective_from,
               dv.effective_to,
               dv.as_of_date
        FROM {POLICY_CA_RETRIEVAL_TABLE} AS e
        JOIN {POLICY_CA_CHUNK_TABLE} AS c ON c.id = e.chunk_id
        JOIN {POLICY_CA_DOC_TEXT_TABLE} AS dt ON dt.id = c.doc_text_id
        JOIN {POLICY_CA_DOC_VERSION_TABLE} AS dv ON dv.id = dt.doc_version_id
        JOIN {POLICY_CA_DOC_WORK_TABLE} AS dw ON dw.id = dv.doc_work_id
        LEFT JOIN {POLICY_CA_JURISDICTION_TABLE} AS j ON j.id = dw.jurisdiction_id
        LEFT JOIN {POLICY_CA_ISSUING_BODY_TABLE} AS ib ON ib.id = dw.issuing_body_id
        WHERE e.model = %s
        AND e.{retrieval_column} IS NOT NULL
        AND {filter_sql}
        ORDER BY retrieval_distance ASC OFFSET %s LIMIT %s
    """
    values = (vector, DEFAULT_EMBEDDING_MODEL, *filter_values, 0, SUB_QUERY_COUNT)
    return sql, values


def template_bm25_search_policy_ca(
    table_name: str,
    keywords: list[str],
    bm25_weight: float = DEFAULT_BM25_WEIGHT,
    retrieval_column: str = POLICY_CA_RETRIEVAL_COLUMN,
    source_slugs: Optional[list[str]] = None,
    source_slug_like: Optional[str] = None,
    instrument_types: Optional[list[str]] = None,
    bindingness: Optional[list[str]] = None,
    binding_scope: Optional[list[str]] = None,
    doc_status: Optional[list[str]] = None,
    jurisdiction_codes: Optional[list[str]] = None,
    issuing_body_ids: Optional[list[str]] = None,
    issuing_body_names: Optional[list[str]] = None,
    date_range_start: Optional[Any] = None,
    date_range_end: Optional[Any] = None,
    min_chars: int = DEFAULT_MIN_CHARS,
) -> tuple[str, tuple[Any, ...]]:
    del table_name
    del retrieval_column
    filter_sql, filter_values = _build_filter_sql(
        source_slugs=source_slugs,
        source_slug_like=source_slug_like,
        instrument_types=instrument_types,
        bindingness=bindingness,
        binding_scope=binding_scope,
        doc_status=doc_status,
        jurisdiction_codes=jurisdiction_codes,
        issuing_body_ids=issuing_body_ids,
        issuing_body_names=issuing_body_names,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        min_chars=min_chars,
    )

    normalized_keywords = _normalize_strings(keywords)
    if not normalized_keywords:
        sql = f"""
            SELECT c.id::text AS chunk_id,
                   c.doc_text_id::text AS doc_text_id,
                   c.source_slug,
                   c.content,
                   COALESCE(c.content_chars, length(c.content)) AS content_chars,
                   0::float AS bm25_score,
                   dv.id::text AS doc_version_id,
                   dw.id::text AS doc_work_id,
                   dw.title AS doc_title,
                   dw.instrument::text AS instrument,
                   dw.binding::text AS bindingness,
                   dw.binding_scope::text AS binding_scope,
                   dw.canonical_citation,
                   dw.canonical_key,
                   j.code AS jurisdiction_code,
                   j.name AS jurisdiction_name,
                   ib.id::text AS issuing_body_id,
                   ib.name AS issuing_body,
                   dv.status::text AS doc_status,
                   dv.kind::text AS version_kind,
                   dv.authored_at,
                   dv.published_at,
                   dv.effective_from,
                   dv.effective_to,
                   dv.as_of_date
            FROM {POLICY_CA_CHUNK_TABLE} AS c
            JOIN {POLICY_CA_DOC_TEXT_TABLE} AS dt ON dt.id = c.doc_text_id
            JOIN {POLICY_CA_DOC_VERSION_TABLE} AS dv ON dv.id = dt.doc_version_id
            JOIN {POLICY_CA_DOC_WORK_TABLE} AS dw ON dw.id = dv.doc_work_id
            LEFT JOIN {POLICY_CA_JURISDICTION_TABLE} AS j ON j.id = dw.jurisdiction_id
            LEFT JOIN {POLICY_CA_ISSUING_BODY_TABLE} AS ib ON ib.id = dw.issuing_body_id
            WHERE {filter_sql}
            ORDER BY c.id DESC OFFSET %s LIMIT %s
        """
        values = (*filter_values, 0, SUB_QUERY_COUNT)
        return sql, values

    query_text = build_keyword_query(
        normalized_keywords,
        base_weight=bm25_weight + 1,
    )
    candidate_k = bm25_candidate_k(SUB_QUERY_COUNT)

    sql = f"""
        WITH bm25_hits AS (
            SELECT h.ctid, h.score
            FROM psql_bm25s_query_hits(
                '{POLICY_CA_CHUNK_BM25_INDEX}'::regclass,
                %s,
                %s,
                NULL,
                {str(BM25_QUERY_LOWERCASE).upper()},
                NULL,
                {str(BM25_QUERY_STEM_ENGLISH).upper()},
                {str(BM25_QUERY_FOLD_DIACRITICS).upper()}
            ) AS h
        )
        SELECT c.id::text AS chunk_id,
               c.doc_text_id::text AS doc_text_id,
               c.source_slug,
               c.content,
               COALESCE(c.content_chars, length(c.content)) AS content_chars,
               bm25_hits.score AS bm25_score,
               dv.id::text AS doc_version_id,
               dw.id::text AS doc_work_id,
               dw.title AS doc_title,
               dw.instrument::text AS instrument,
               dw.binding::text AS bindingness,
               dw.binding_scope::text AS binding_scope,
               dw.canonical_citation,
               dw.canonical_key,
               j.code AS jurisdiction_code,
               j.name AS jurisdiction_name,
               ib.id::text AS issuing_body_id,
               ib.name AS issuing_body,
               dv.status::text AS doc_status,
               dv.kind::text AS version_kind,
               dv.authored_at,
               dv.published_at,
               dv.effective_from,
               dv.effective_to,
               dv.as_of_date
        FROM bm25_hits
        JOIN {POLICY_CA_CHUNK_TABLE} AS c ON c.ctid = bm25_hits.ctid
        JOIN {POLICY_CA_DOC_TEXT_TABLE} AS dt ON dt.id = c.doc_text_id
        JOIN {POLICY_CA_DOC_VERSION_TABLE} AS dv ON dv.id = dt.doc_version_id
        JOIN {POLICY_CA_DOC_WORK_TABLE} AS dw ON dw.id = dv.doc_work_id
        LEFT JOIN {POLICY_CA_JURISDICTION_TABLE} AS j ON j.id = dw.jurisdiction_id
        LEFT JOIN {POLICY_CA_ISSUING_BODY_TABLE} AS ib ON ib.id = dw.issuing_body_id
        WHERE {filter_sql}
        ORDER BY bm25_score DESC, c.id OFFSET %s LIMIT %s
    """
    values = (query_text, candidate_k, *filter_values, 0, SUB_QUERY_COUNT)
    return sql, values


def _get_score_weights(
    use_bm25: bool,
    use_vector: bool,
    bm25_weight: float,
    vector_weight: float,
) -> tuple[float, float]:
    if use_bm25 and use_vector:
        total = bm25_weight + vector_weight
        if total <= 0:
            return 0.5, 0.5
        return bm25_weight / total, vector_weight / total
    if use_bm25:
        return 1.0, 0.0
    if use_vector:
        return 0.0, 1.0
    return 0.0, 0.0


def _build_url_source(meta: dict[str, Any]) -> str:
    url = meta.get('canonical_url') or meta.get('source_homepage')
    if isinstance(url, str):
        return url
    return ''


def _select_pub_date(meta: dict[str, Any]) -> Optional[str]:
    for field in ('as_of_date', 'effective_from', 'published_at', 'authored_at'):
        value = meta.get(field)
        iso = _to_iso(value)
        if iso:
            return iso
    return None


def _normalize_temporal_fields(meta: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(meta)
    for field in (
        'authored_at',
        'published_at',
        'effective_from',
        'effective_to',
        'as_of_date',
    ):
        normalized[field] = _to_iso(normalized.get(field))
    return normalized


def pack_policy_ca_meta(meta: dict[str, Any]) -> dict[str, Any]:
    meta = _normalize_temporal_fields(meta)
    doc_text_id = str(meta.get('doc_text_id') or '').strip()
    chunk_id = str(
        meta.get('top_chunk_id') or meta.get('chunk_id') or ''
    ).strip()
    item_id = str(meta.get('id') or '').strip()
    if not item_id:
        if doc_text_id:
            item_id = f'{POLICY_CA}:doc_text_id:{doc_text_id}'
        elif chunk_id:
            item_id = f'{POLICY_CA}:chunk_id:{chunk_id}'

    title = (
        meta.get('doc_title')
        or meta.get('canonical_citation')
        or meta.get('canonical_key')
        or 'Untitled policy document'
    )
    snippet = meta.get('snippet') or _format_snippet(
        meta.get('content') or meta.get('chunk_content'),
        DEFAULT_SNIPPET_CHARS,
    )
    issuing_body = meta.get('issuing_body')
    instrument = meta.get('instrument')
    base_url = get_public_base_url()

    organizations: list[str] = []
    if isinstance(issuing_body, str) and issuing_body.strip():
        organizations.append(issuing_body.strip())

    categories: list[str] = []
    if isinstance(instrument, str) and instrument.strip():
        categories.append(instrument.strip())

    extended = {
        'doc_text_id': doc_text_id,
        'doc_version_id': meta.get('doc_version_id'),
        'doc_work_id': meta.get('doc_work_id'),
        'chunk_id': chunk_id,
        'source_slug': meta.get('source_slug'),
        'instrument': instrument,
        'bindingness': meta.get('bindingness'),
        'binding_scope': meta.get('binding_scope'),
        'canonical_citation': meta.get('canonical_citation'),
        'canonical_key': meta.get('canonical_key'),
        'jurisdiction_code': meta.get('jurisdiction_code'),
        'jurisdiction_name': meta.get('jurisdiction_name'),
        'issuing_body_id': meta.get('issuing_body_id'),
        'issuing_body': issuing_body,
        'doc_status': meta.get('doc_status'),
        'version_kind': meta.get('version_kind'),
        'authored_at': _to_iso(meta.get('authored_at')),
        'published_at': _to_iso(meta.get('published_at')),
        'effective_from': _to_iso(meta.get('effective_from')),
        'effective_to': _to_iso(meta.get('effective_to')),
        'as_of_date': _to_iso(meta.get('as_of_date')),
        'canonical_url': meta.get('canonical_url'),
        'source_homepage': meta.get('source_homepage'),
    }

    return {
        'id': item_id,
        'doi': '',
        'title': title,
        'abstract': snippet,
        'introduction': '',
        'authors': [],
        'organizations': organizations,
        'categories': categories,
        'pub_date': _select_pub_date(meta),
        'journal': meta.get('source_slug') or '',
        'license': '',
        'reference_count': 0,
        'url_ii': f'{base_url}/documents/{item_id}' if item_id else '',
        'url_source': _build_url_source(meta),
        'url_markdown': (
            f'{base_url}/api/markdown/plain/{item_id}' if item_id else ''
        ),
        'extended': extended,
    }


async def _resolve_policy_ca_doc_text_id(identifier: str) -> Optional[str]:
    source, id_type, id_value = parse_identifier(identifier)
    if source != POLICY_CA:
        raise ValueError(f'Unsupported identifier source: {source}')

    if id_type == 'doc_text_id':
        sql = f"""
            SELECT id::text AS doc_text_id
            FROM {POLICY_CA_DOC_TEXT_TABLE}
            WHERE id = %s::uuid
            LIMIT 1
        """
        rows = await execute_query(sql, (str(id_value),), access_mode='read')
        if not rows:
            return None
        return rows[0].get('doc_text_id')

    sql = f"""
        SELECT doc_text_id::text AS doc_text_id
        FROM {POLICY_CA_CHUNK_TABLE}
        WHERE id = %s::uuid
        LIMIT 1
    """
    rows = await execute_query(sql, (str(id_value),), access_mode='read')
    if not rows:
        return None
    return rows[0].get('doc_text_id')


async def _fetch_policy_ca_document(
    doc_text_id: str,
    *,
    include_text_content: bool = False,
) -> Optional[dict[str, Any]]:
    text_content_select = (
        'dt.text_content' if include_text_content else 'NULL::text AS text_content'
    )
    sql = f"""
        SELECT dt.id::text AS doc_text_id,
               dv.id::text AS doc_version_id,
               dw.id::text AS doc_work_id,
               dw.title AS doc_title,
               dw.instrument::text AS instrument,
               dw.binding::text AS bindingness,
               dw.binding_scope::text AS binding_scope,
               dw.canonical_citation,
               dw.canonical_key,
               j.code AS jurisdiction_code,
               j.name AS jurisdiction_name,
               ib.id::text AS issuing_body_id,
               ib.name AS issuing_body,
               dv.status::text AS doc_status,
               dv.kind::text AS version_kind,
               dv.authored_at,
               dv.published_at,
               dv.effective_from,
               dv.effective_to,
               dv.as_of_date,
               fc.chunk_id,
               fc.source_slug,
               fc.content AS chunk_content,
               fc.content_chars,
               cl.url AS canonical_url,
               src.homepage_url AS source_homepage,
               {text_content_select}
        FROM {POLICY_CA_DOC_TEXT_TABLE} AS dt
        JOIN {POLICY_CA_DOC_VERSION_TABLE} AS dv ON dv.id = dt.doc_version_id
        JOIN {POLICY_CA_DOC_WORK_TABLE} AS dw ON dw.id = dv.doc_work_id
        LEFT JOIN {POLICY_CA_JURISDICTION_TABLE} AS j ON j.id = dw.jurisdiction_id
        LEFT JOIN {POLICY_CA_ISSUING_BODY_TABLE} AS ib ON ib.id = dw.issuing_body_id
        LEFT JOIN LATERAL (
            SELECT c.id::text AS chunk_id,
                   c.source_slug,
                   c.content,
                   COALESCE(c.content_chars, length(c.content)) AS content_chars
            FROM {POLICY_CA_CHUNK_TABLE} AS c
            WHERE c.doc_text_id = dt.id
            ORDER BY c.ordinal
            LIMIT 1
        ) AS fc ON TRUE
        LEFT JOIN LATERAL (
            SELECT cl.url
            FROM {POLICY_CA_CANONICAL_LOCATION_TABLE} AS cl
            WHERE cl.doc_version_id = dv.id
            ORDER BY cl.id
            LIMIT 1
        ) AS cl ON TRUE
        LEFT JOIN {POLICY_CA_SOURCE_TABLE} AS src ON src.slug = fc.source_slug
        WHERE dt.id = %s::uuid
        LIMIT 1
    """
    rows = await execute_query(sql, (doc_text_id,), access_mode='read')
    return rows[0] if rows else None


async def _fetch_policy_ca_chunks(
    doc_text_id: str,
    *,
    limit: Optional[int] = None,
) -> list[dict[str, Any]]:
    sql = f"""
        SELECT c.id::text AS chunk_id,
               c.ordinal,
               c.char_start,
               c.char_end,
               c.content,
               c.source_slug,
               COALESCE(c.content_chars, length(c.content)) AS content_chars
        FROM {POLICY_CA_CHUNK_TABLE} AS c
        WHERE c.doc_text_id = %s::uuid
        ORDER BY c.ordinal
    """
    values: list[Any] = [doc_text_id]
    if limit and limit > 0:
        sql += ' LIMIT %s'
        values.append(limit)
    return await execute_query(sql, tuple(values), access_mode='read')


async def _fetch_policy_ca_chunk(chunk_id: str) -> Optional[dict[str, Any]]:
    sql = f"""
        SELECT c.id::text AS chunk_id,
               c.doc_text_id::text AS doc_text_id,
               c.ordinal,
               c.char_start,
               c.char_end,
               c.content,
               c.source_slug,
               COALESCE(c.content_chars, length(c.content)) AS content_chars
        FROM {POLICY_CA_CHUNK_TABLE} AS c
        WHERE c.id = %s::uuid
        LIMIT 1
    """
    rows = await execute_query(sql, (chunk_id,), access_mode='read')
    return rows[0] if rows else None


def build_policy_ca_markdown(
    document: dict[str, Any],
    chunks: list[dict[str, Any]],
) -> str:
    doc_text_id = document.get('doc_text_id') or ''
    title = (
        document.get('doc_title')
        or document.get('canonical_citation')
        or document.get('canonical_key')
        or doc_text_id
    )
    lines = [f'# {title}', '']

    lines.extend([
        '## Metadata',
        f'- ID: {POLICY_CA}:doc_text_id:{doc_text_id}' if doc_text_id else '',
        f"- Source: {document.get('source_slug') or 'N/A'}",
        f"- Instrument: {document.get('instrument') or 'N/A'}",
        f"- Bindingness: {document.get('bindingness') or 'N/A'}",
        f"- Binding scope: {document.get('binding_scope') or 'N/A'}",
        f"- Jurisdiction: {document.get('jurisdiction_code') or 'N/A'}",
        f"- Issuing body: {document.get('issuing_body') or 'N/A'}",
        f"- Status: {document.get('doc_status') or 'N/A'}",
        f"- Version kind: {document.get('version_kind') or 'N/A'}",
        f"- Canonical citation: {document.get('canonical_citation') or 'N/A'}",
        f"- Canonical key: {document.get('canonical_key') or 'N/A'}",
        f"- As-of date: {_to_iso(document.get('as_of_date')) or 'N/A'}",
    ])

    body = document.get('text_content')
    if not body:
        body = '\n\n'.join(chunk.get('content') or '' for chunk in chunks)
    if not body:
        body = document.get('chunk_content') or ''
    if body and len(body) > 400000:
        body = body[:400000] + '\n\n...'

    lines.extend([
        '',
        '## Content',
        body or 'No document text available.',
    ])
    return '\n'.join(line for line in lines if line is not None)


async def get_policy_ca_meta_by_id(identifier: str) -> Optional[dict[str, Any]]:
    source, id_type, id_value = parse_identifier(identifier)
    if source != POLICY_CA:
        return None

    doc_text_id = str(id_value)
    target_chunk: Optional[dict[str, Any]] = None
    if id_type == 'chunk_id':
        target_chunk = await _fetch_policy_ca_chunk(str(id_value))
        doc_text_id = (
            str(target_chunk.get('doc_text_id'))
            if target_chunk and target_chunk.get('doc_text_id')
            else ''
        )
    if not doc_text_id:
        return None

    raw = await _fetch_policy_ca_document(doc_text_id, include_text_content=False)
    if not raw:
        return None

    raw['id'] = f'{POLICY_CA}:doc_text_id:{doc_text_id}'
    raw['top_chunk_id'] = raw.get('chunk_id')
    if id_type == 'chunk_id':
        raw['chunk_id'] = str(id_value)
        raw['top_chunk_id'] = str(id_value)
        if target_chunk:
            raw['chunk_content'] = target_chunk.get('content') or ''
            raw['source_slug'] = (
                target_chunk.get('source_slug') or raw.get('source_slug')
            )
            raw['content_chars'] = (
                target_chunk.get('content_chars') or raw.get('content_chars')
            )
    raw['content'] = raw.get('chunk_content') or ''
    raw['snippet'] = _format_snippet(
        raw.get('content'),
        DEFAULT_SNIPPET_CHARS,
    )
    return pack_policy_ca_meta(raw)


async def get_policy_ca_markdown_content(
    identifier: str,
    force_fetch: bool = False,
    fast: bool = False,
) -> tuple[Optional[str], Optional[str]]:
    del force_fetch
    doc_text_id = await _resolve_policy_ca_doc_text_id(identifier)
    if not doc_text_id:
        return None, None

    document = await _fetch_policy_ca_document(
        doc_text_id,
        include_text_content=not fast,
    )
    if not document:
        return None, None

    chunks: list[dict[str, Any]] = []
    if not document.get('text_content'):
        chunk_limit = 20 if fast else None
        chunks = await _fetch_policy_ca_chunks(doc_text_id, limit=chunk_limit)

    markdown = build_policy_ca_markdown(document, chunks)
    if fast and len(markdown) > 12000:
        markdown = markdown[:12000] + '\n\n...'
    return None, markdown


async def get_policy_ca_knowledge_cutoff_date() -> Optional[str]:
    sql = f"""
        SELECT MAX(
            coalesce(as_of_date, effective_from, published_at, authored_at)
        ) AS cutoff
        FROM {POLICY_CA_DOC_VERSION_TABLE}
    """
    rows = await execute_query(sql, (), access_mode='read')
    if not rows:
        return None
    return _to_iso(rows[0].get('cutoff'))


class QueryConfigurationPolicyCA(BaseModel):
    refine_query: bool = True
    rerank: bool = True
    bm25_weight: float = DEFAULT_BM25_WEIGHT
    vector_weight: float = DEFAULT_VECTOR_WEIGHT
    hybrid_strategy: str = DEFAULT_HYBRID_STRATEGY
    hybrid_rrf_k: int = DEFAULT_HYBRID_RRF_K
    retrieval_column: str = POLICY_CA_RETRIEVAL_COLUMN
    min_chars: int = DEFAULT_MIN_CHARS
    snippet_chars: int = DEFAULT_SNIPPET_CHARS
    source_slugs: Optional[list[str]] = None
    source_slug_like: Optional[str] = None
    instrument_types: Optional[list[str]] = None
    bindingness: Optional[list[str]] = None
    binding_scope: Optional[list[str]] = None
    doc_status: Optional[list[str]] = None
    jurisdiction_codes: Optional[list[str]] = None
    issuing_body_ids: Optional[list[str]] = None
    issuing_body_names: Optional[list[str]] = None
    date_range_start: Optional[str] = None
    date_range_end: Optional[str] = None
    refresh: bool = False
    model_config = ConfigDict(
        json_schema_extra={
            'example': {
                'refine_query': True,
                'rerank': True,
                'bm25_weight': 0.8,
                'vector_weight': 0.2,
                'hybrid_strategy': 'rrf',
                'hybrid_rrf_k': 60,
                'min_chars': 0,
                'snippet_chars': 280,
                'source_slugs': ['ca_leginfo_pubinfo'],
                'instrument_types': ['bill'],
                'bindingness': ['binding'],
                'binding_scope': ['unspecified'],
                'doc_status': ['effective'],
                'jurisdiction_codes': ['US-CA'],
                'date_range_start': None,
                'date_range_end': None,
                'refresh': False,
            }
        }
    )


async def query_policy_ca(
    topic,
    max_results: int = DEFAULT_RESULTS,
    config: QueryConfigurationPolicyCA = QueryConfigurationPolicyCA(),
    agent_request: bool = False,
    debug: bool = False,
):
    print('QUERY POLICY_CA: Input ============================================')
    print(topic, max_results, config)

    if isinstance(config, dict):
        config = QueryConfigurationPolicyCA(**config)

    max_results = min(max_results, MAX_RESULTS)
    if agent_request:
        print('🤖  Call from agent request.')
        config.rerank = False
        max_results = max(1, int(max_results * RERANK_FACTOR))

    if config.bm25_weight < 0 or config.vector_weight < 0:
        raise ValueError('bm25_weight and vector_weight must be >= 0')
    if config.bm25_weight == 0 and config.vector_weight == 0:
        raise ValueError('bm25_weight and vector_weight cannot both be 0')

    query_cache_key = {
        'dataset': POLICY_CA,
        'query': topic,
        'config': config.model_dump(),
    }
    del query_cache_key['config']['refresh']
    if config.refresh:
        print(f'🔍 Skipping query cache: {query_cache_key}')
    else:
        cached_result = await query_cache_async(query_cache_key, pack_policy_ca_meta)
        if cached_result:
            return cached_result

    tp_resp = None
    if isinstance(topic, dict) and ('sentences' in topic or 'keywords' in topic):
        tp_resp = {
            'sentences': topic.get('sentences', []),
            'keywords': topic.get('keywords', []),
        }

    if not isinstance(topic, str):
        topic = json.dumps(topic).replace('"', ' ').replace('{', ' ').replace(
            '}', ' '
        ).strip()

    if not tp_resp:
        tp_resp = {'sentences': [topic], 'keywords': [topic]}
        if config.refine_query:
            print('> Refining query...')
            try:
                refined_resp = await refine_query(topic)
                assert isinstance(refined_resp, dict)
                assert 'sentences' in refined_resp and 'keywords' in refined_resp
                tp_resp = refined_resp
            except Exception as exc:
                print(f'Error refining query: {exc}')
                print('Failed to refine query, using original topic.')

    tp_resp['sentences'] = tp_resp['sentences'][:MAX_SUBQUERY_COUNT]
    tp_resp['keywords'] = tp_resp['keywords'][:MAX_SUBQUERY_COUNT]
    print('Parsed query: ', tp_resp)

    query_vector = None
    vector_unavailable = False
    if config.vector_weight > 0 and tp_resp['sentences']:
        try:
            query_vector = await text_encode(
                ', '.join(tp_resp['sentences']),
                query=True,
            )
            if not query_vector:
                vector_unavailable = True
                print(
                    '⚠️ policy_ca vector embedding returned empty response; '
                    'falling back to lexical retrieval when possible.'
                )
        except Exception as exc:
            vector_unavailable = True
            print(
                '⚠️ policy_ca vector embedding unavailable, '
                f'falling back to lexical retrieval: {exc}'
            )
            query_vector = None

    search_filter_args = {
        'retrieval_column': config.retrieval_column,
        'source_slugs': config.source_slugs,
        'source_slug_like': config.source_slug_like,
        'instrument_types': config.instrument_types,
        'bindingness': config.bindingness,
        'binding_scope': config.binding_scope,
        'doc_status': config.doc_status,
        'jurisdiction_codes': config.jurisdiction_codes,
        'issuing_body_ids': config.issuing_body_ids,
        'issuing_body_names': config.issuing_body_names,
        'date_range_start': config.date_range_start,
        'date_range_end': config.date_range_end,
        'min_chars': config.min_chars,
    }

    task_kinds: list[str] = []
    tasks: list[asyncio.Task] = []
    degraded_to_bm25 = False
    effective_bm25_weight = config.bm25_weight

    run_bm25 = config.bm25_weight > 0 and (
        bool(tp_resp['keywords']) or not tp_resp['sentences']
    )
    run_vector = config.vector_weight > 0 and bool(query_vector)
    if (
        vector_unavailable
        and not run_vector
        and not run_bm25
    ):
        run_bm25 = True
        degraded_to_bm25 = True
        effective_bm25_weight = max(config.bm25_weight, DEFAULT_BM25_WEIGHT)
        print(
            '⚠️ policy_ca switched to BM25 fallback because vector retrieval '
            'is unavailable.'
        )

    print(
        '> policy_ca retrieval plan: '
        f'run_bm25={run_bm25}, run_vector={run_vector}, '
        f'hybrid_strategy={config.hybrid_strategy}, '
        f'weights=({config.bm25_weight}, {config.vector_weight}), '
        f'degraded_to_bm25={degraded_to_bm25}'
    )

    bm25_keywords = list(tp_resp['keywords'] or [])
    if degraded_to_bm25 and not bm25_keywords:
        bm25_keywords = list(tp_resp['sentences'] or [])
    if not bm25_keywords:
        bm25_keywords = ['']

    if run_bm25:
        task_kinds.append('bm25')
        tasks.append(asyncio.create_task(_perform_bm25_search(
            bm25_keywords,
            template_bm25_search_policy_ca,
            POLICY_CA_CHUNK_TABLE,
            ext_args={
                **search_filter_args,
                'bm25_weight': effective_bm25_weight,
            },
        )))

    if run_vector:
        task_kinds.append('vector')
        tasks.append(asyncio.create_task(_perform_embedding_search(
            query_vector,
            template_vector_search_policy_ca,
            POLICY_CA_RETRIEVAL_TABLE,
            ext_args=search_filter_args,
        )))

    task_results = await asyncio.gather(*tasks) if tasks else []
    if tasks:
        counts = {
            kind: len(rows)
            for kind, rows in zip(task_kinds, task_results)
        }
        print(f'> policy_ca retrieval raw counts: {counts}')
    else:
        print('> policy_ca retrieval raw counts: no tasks executed')

    chunk_rows: dict[str, dict[str, Any]] = {}
    bm25_ranks: dict[str, int] = {}
    vector_ranks: dict[str, int] = {}

    for kind, rows in zip(task_kinds, task_results):
        for idx, row in enumerate(rows):
            chunk_id = row.get('chunk_id')
            if not chunk_id:
                continue
            if kind == 'bm25' and chunk_id not in bm25_ranks:
                bm25_ranks[chunk_id] = idx + 1
            if kind == 'vector' and chunk_id not in vector_ranks:
                vector_ranks[chunk_id] = idx + 1

            existing = chunk_rows.get(chunk_id)
            current = {
                'chunk_id': chunk_id,
                'doc_text_id': row.get('doc_text_id'),
                'source_slug': row.get('source_slug'),
                'content': row.get('content') or '',
                'content_chars': row.get('content_chars') or 0,
                'retrieval_distance': (
                    float(row.get('retrieval_distance'))
                    if row.get('retrieval_distance') is not None
                    else MAX_DISTANCE
                ),
                'bm25_score': (
                    float(row.get('bm25_score'))
                    if row.get('bm25_score') is not None
                    else 0.0
                ),
                'doc_version_id': row.get('doc_version_id'),
                'doc_work_id': row.get('doc_work_id'),
                'doc_title': row.get('doc_title'),
                'instrument': row.get('instrument'),
                'bindingness': row.get('bindingness'),
                'binding_scope': row.get('binding_scope'),
                'canonical_citation': row.get('canonical_citation'),
                'canonical_key': row.get('canonical_key'),
                'jurisdiction_code': row.get('jurisdiction_code'),
                'jurisdiction_name': row.get('jurisdiction_name'),
                'issuing_body_id': row.get('issuing_body_id'),
                'issuing_body': row.get('issuing_body'),
                'doc_status': row.get('doc_status'),
                'version_kind': row.get('version_kind'),
                'authored_at': row.get('authored_at'),
                'published_at': row.get('published_at'),
                'effective_from': row.get('effective_from'),
                'effective_to': row.get('effective_to'),
                'as_of_date': row.get('as_of_date'),
            }
            if not existing:
                chunk_rows[chunk_id] = current
                continue
            existing['bm25_score'] = max(
                existing.get('bm25_score', 0.0),
                current.get('bm25_score', 0.0),
            )
            existing['retrieval_distance'] = min(
                existing.get('retrieval_distance', MAX_DISTANCE),
                current.get('retrieval_distance', MAX_DISTANCE),
            )
            if not existing.get('content') and current.get('content'):
                existing['content'] = current['content']
            for key, value in current.items():
                if existing.get(key) is None and value is not None:
                    existing[key] = value

    merged_chunks = list(chunk_rows.values())
    if not merged_chunks:
        print('> policy_ca retrieval produced no chunks after merge')
        return []

    bm25_weight, vector_weight = _get_score_weights(
        bool(bm25_ranks),
        bool(vector_ranks),
        config.bm25_weight,
        config.vector_weight,
    )

    max_bm25 = max((row.get('bm25_score') or 0.0) for row in merged_chunks)
    vector_sims = [
        1.0 / (1.0 + (row.get('retrieval_distance') or MAX_DISTANCE))
        for row in merged_chunks
    ]
    max_sim = max(vector_sims) if vector_sims else 0.0

    for row in merged_chunks:
        chunk_id = row['chunk_id']
        if (
            config.hybrid_strategy == 'rrf'
            and bm25_weight > 0
            and vector_weight > 0
            and bm25_ranks
            and vector_ranks
        ):
            score = 0.0
            bm25_rank = bm25_ranks.get(chunk_id)
            if bm25_rank is not None:
                score += bm25_weight / (max(1, config.hybrid_rrf_k) + bm25_rank)
            vector_rank = vector_ranks.get(chunk_id)
            if vector_rank is not None:
                score += (
                    vector_weight / (max(1, config.hybrid_rrf_k) + vector_rank)
                )
            row['hybrid_score'] = score
            row['fusion_score'] = score
        else:
            bm25_norm = (
                (row.get('bm25_score') or 0.0) / max_bm25 if max_bm25 > 0 else 0.0
            )
            vec_sim = 1.0 / (1.0 + (row.get('retrieval_distance') or MAX_DISTANCE))
            vec_norm = vec_sim / max_sim if max_sim > 0 else 0.0
            score = (bm25_weight * bm25_norm) + (vector_weight * vec_norm)
            row['hybrid_score'] = (
                score if bm25_weight > 0 and vector_weight > 0 else None
            )
            row['fusion_score'] = score

    merged_chunks = sorted(
        merged_chunks,
        key=lambda item: item.get('fusion_score') or 0.0,
        reverse=True,
    )
    merged_chunks = merged_chunks[: max(
        max_results,
        min(MAX_RERANK_INPUT_LEN, int(max_results * RERANK_FACTOR)),
    )]

    rerank_success = False
    if config.rerank and len(merged_chunks) > 1:
        print('> Reranking...')
        print('> Input size: ', len(merged_chunks))
        try:
            docs = [
                '\n'.join([
                    f"Title: {row.get('doc_title') or ''}",
                    f"Content: {(row.get('content') or '')[:2048]}",
                ])
                for row in merged_chunks
            ]
            scores = await rerank(topic, docs)
            for idx, score in enumerate(scores):
                merged_chunks[idx]['rank_score'] = score
            rerank_success = True
        except Exception as exc:
            print(f'Error: {exc}')

    if not rerank_success:
        for row in merged_chunks:
            row['rank_score'] = row.get('fusion_score') or 0.0

    merged_chunks = sorted(
        merged_chunks,
        key=lambda item: item.get('rank_score') or 0.0,
        reverse=True,
    )

    final_results: list[dict[str, Any]] = []
    seen_doc_text_ids: set[str] = set()
    for row in merged_chunks:
        normalized_row = _normalize_temporal_fields(row)
        doc_text_id = str(normalized_row.get('doc_text_id') or '').strip()
        if not doc_text_id:
            continue
        if doc_text_id in seen_doc_text_ids:
            continue
        seen_doc_text_ids.add(doc_text_id)
        normalized_row['id'] = f'{POLICY_CA}:doc_text_id:{doc_text_id}'
        normalized_row['top_chunk_id'] = normalized_row.get('chunk_id')
        normalized_row['snippet'] = _format_snippet(
            normalized_row.get('content'),
            config.snippet_chars,
        )
        final_results.append(normalized_row)
        if len(final_results) >= max_results:
            break

    print(
        '> policy_ca retrieval summary: '
        f'merged_chunks={len(merged_chunks)}, '
        f'final_documents={len(final_results)}'
    )

    if final_results and not degraded_to_bm25:
        await upsert_cache_async(query_cache_key, final_results, debug=debug)
    elif final_results and degraded_to_bm25:
        print(
            '⚠️ policy_ca skipped cache update because retrieval was '
            'degraded to BM25 fallback.'
        )
    return pack_resp_for_agent(final_results, pack_policy_ca_meta)


async def query_policy_ca_tool(
    topic_descriptions: Optional[list[str]] = None,
    topic_keywords: Optional[list[str]] = None,
    max_results: int = MAX_RESULTS,
    bm25_weight: float = DEFAULT_BM25_WEIGHT,
    vector_weight: float = DEFAULT_VECTOR_WEIGHT,
    hybrid_strategy: str = DEFAULT_HYBRID_STRATEGY,
    hybrid_rrf_k: int = DEFAULT_HYBRID_RRF_K,
    min_chars: int = DEFAULT_MIN_CHARS,
    source_slugs: Optional[list[str]] = None,
    source_slug_like: Optional[str] = None,
    instrument_types: Optional[list[str]] = None,
    bindingness: Optional[list[str]] = None,
    binding_scope: Optional[list[str]] = None,
    doc_status: Optional[list[str]] = None,
    jurisdiction_codes: Optional[list[str]] = None,
    issuing_body_ids: Optional[list[str]] = None,
    issuing_body_names: Optional[list[str]] = None,
    date_range_start: Optional[str] = None,
    date_range_end: Optional[str] = None,
):
    """
Query California policy documents by topic descriptions/keywords and filters.

This tool supports lexical and vector retrieval. You can control which index
source is emphasized by adjusting `bm25_weight` and `vector_weight`.

Args:
    - topic_descriptions: Semantic descriptions for vector search.
    - topic_keywords: Keywords for BM25 search.
    - max_results: Max returned documents (default 20).
    - bm25_weight: Lexical retrieval weight (use 0 to disable BM25).
    - vector_weight: Vector retrieval weight (use 0 to disable vector).
    - hybrid_strategy: `rrf` or `weighted` when both sources are enabled.
    - hybrid_rrf_k: RRF k parameter when hybrid_strategy is `rrf`.
    - min_chars: Minimum chunk length filter.
    - source_slugs/source_slug_like: Source filters.
    - instrument_types/bindingness/binding_scope/doc_status: Enum filters.
    - jurisdiction_codes/issuing_body_ids/issuing_body_names: Scope filters.
    - date_range_start/date_range_end: Optional date range filters.

Tip:
    - When the user asks for the latest, newest, most recent, current,
      or recent policy documents, explicitly use `date_range_start` /
      `date_range_end` instead of relying on topical relevance alone.
    - Reasonable defaults for recency intent: start with a narrow
      recent window for `latest` / `newest` / `most recent`, use a
      broader recent window for `recent`, and widen gradually only if
      the first pass is too sparse.
    - If the user asks for current regulatory or policy materials,
      combine date filters with high-precision lexical constraints such
      as agency names, rule numbers, form names, or exact titles
      whenever available.

Returns:
    List of unified policy document metadata.
    """

    config = QueryConfigurationPolicyCA(
        refine_query=False,
        bm25_weight=bm25_weight,
        vector_weight=vector_weight,
        hybrid_strategy=hybrid_strategy,
        hybrid_rrf_k=hybrid_rrf_k,
        min_chars=min_chars,
        source_slugs=source_slugs,
        source_slug_like=source_slug_like,
        instrument_types=instrument_types,
        bindingness=bindingness,
        binding_scope=binding_scope,
        doc_status=doc_status,
        jurisdiction_codes=jurisdiction_codes,
        issuing_body_ids=issuing_body_ids,
        issuing_body_names=issuing_body_names,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
    )

    try:
        return await query_policy_ca(
            {
                'sentences': topic_descriptions if topic_descriptions else [],
                'keywords': topic_keywords if topic_keywords else [],
            },
            max_results=max_results,
            config=config,
            agent_request=True,
        )
    except Exception as exc:
        import traceback
        print(f'⚠️  Error querying policy_ca: {exc}')
        print(f'Error type: {type(exc).__name__}')
        print(f'Traceback: {traceback.format_exc()}')
        return []


async def query_policy_ca_chunks_in_document(
    document_id: str,
    topic_or_keyword: str,
    limit: int = 3,
) -> list[str]:
    print(
        '> policy_ca chunk search: '
        f'document_id={document_id}, limit={limit}'
    )
    doc_text_id = await _resolve_policy_ca_doc_text_id(document_id)
    if not doc_text_id:
        print('> policy_ca chunk search: document not found')
        raise LookupError('Document not found')
    if limit <= 0:
        return []

    query_vectors = None
    try:
        query_vectors = await text_encode([topic_or_keyword], query=True)
    except Exception as exc:
        print(
            '⚠️ policy_ca in-document vector lookup unavailable, '
            f'falling back to BM25: {exc}'
        )
    if query_vectors:
        query_vector = query_vectors[0]
        sql = f"""
            SELECT c.content,
                   (e.embedding_256 <-> %s::vector::halfvec) AS distance
            FROM {POLICY_CA_RETRIEVAL_TABLE} AS e
            JOIN {POLICY_CA_CHUNK_TABLE} AS c ON c.id = e.chunk_id
            WHERE e.model = %s
            AND e.embedding_256 IS NOT NULL
            AND c.doc_text_id = %s::uuid
            ORDER BY distance ASC LIMIT %s
        """
        rows = await execute_query(
            sql,
            (query_vector, DEFAULT_EMBEDDING_MODEL, doc_text_id, limit),
            access_mode='read',
        )
        if rows:
            print(
                '> policy_ca chunk search vector hits: '
                f'{len(rows)}'
            )
            return [row.get('content') or '' for row in rows]

    bm25_query = build_phrase_query(topic_or_keyword or '')
    if not bm25_query:
        return []
    candidate_k = bm25_candidate_k(limit)
    sql = f"""
        WITH bm25_hits AS (
            SELECT h.ctid, h.score
            FROM psql_bm25s_query_hits(
                '{POLICY_CA_CHUNK_BM25_INDEX}'::regclass,
                %s,
                %s,
                NULL,
                {str(BM25_QUERY_LOWERCASE).upper()},
                NULL,
                {str(BM25_QUERY_STEM_ENGLISH).upper()},
                {str(BM25_QUERY_FOLD_DIACRITICS).upper()}
            ) AS h
        )
        SELECT c.content,
               bm25_hits.score AS bm25_score
        FROM bm25_hits
        JOIN {POLICY_CA_CHUNK_TABLE} AS c ON c.ctid = bm25_hits.ctid
        WHERE c.doc_text_id = %s::uuid
        ORDER BY bm25_score DESC, c.ordinal LIMIT %s
    """
    try:
        rows = await execute_query(
            sql,
            (bm25_query, candidate_k, doc_text_id, limit),
            access_mode='read',
        )
        print(f'> policy_ca chunk search bm25 hits: {len(rows)}')
        return [row.get('content') or '' for row in rows]
    except Exception as exc:
        if 'not a psql_bm25s index' not in str(exc):
            raise
        print(
            '> policy_ca chunk search bm25 unavailable; '
            'falling back to built-in FTS',
            flush=True,
        )

    fallback_sql = f"""
        SELECT c.content,
               ts_rank_cd(
                   to_tsvector('english', COALESCE(c.content, '')),
                   websearch_to_tsquery('english', %s)
               ) AS fallback_rank
        FROM {POLICY_CA_CHUNK_TABLE} AS c
        WHERE c.doc_text_id = %s::uuid
          AND to_tsvector('english', COALESCE(c.content, ''))
              @@ websearch_to_tsquery('english', %s)
        ORDER BY fallback_rank DESC, c.ordinal
        LIMIT %s
    """
    rows = await execute_query(
        fallback_sql,
        (topic_or_keyword, doc_text_id, topic_or_keyword, limit),
        access_mode='read',
    )
    print(f'> policy_ca chunk search fallback hits: {len(rows)}')
    return [row.get('content') or '' for row in rows]


__all__ = [
    'POLICY_CA',
    'POLICY_CA_RETRIEVAL_COLUMN',
    'QueryConfigurationPolicyCA',
    'build_policy_ca_markdown',
    'get_policy_ca_knowledge_cutoff_date',
    'get_policy_ca_markdown_content',
    'get_policy_ca_meta_by_id',
    'pack_policy_ca_meta',
    'query_policy_ca',
    'query_policy_ca_chunks_in_document',
    'query_policy_ca_tool',
    'template_bm25_search_policy_ca',
    'template_vector_search_policy_ca',
]
