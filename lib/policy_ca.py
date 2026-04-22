import calendar
import json
import logging
from datetime import date
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict

from lib.bm25_backend import (
    normalize_keywords,
)
from lib.chunk_hybrid import query_hybrid_chunks_in_document
from lib.db import SUB_QUERY_COUNT, execute_query
from lib.ai import (
    refine_query,
    rerank,
    text_encode,
)
from lib.retrieval import (
    DEFAULT_RESULTS,
    get_rerank_input_limit,
    hybrid_bm25_component_sql,
    hybrid_vector_component,
    hybrid_vector_component_sql,
    MAX_RESULTS,
    MAX_SUBQUERY_COUNT,
    RERANK_FACTOR,
    get_public_base_url,
    pack_resp_for_agent,
    parse_identifier,
    query_cache_async,
    upsert_cache_async,
)
from lib.schema import SCHEMA, index_name, table_name

POLICY_CA_SCHEMA = SCHEMA
policy_ca_table_name = table_name

POLICY_CA = 'policy_ca'
POLICY_CA_CHUNK_TABLE = policy_ca_table_name('data_policy_ca_chunks')
POLICY_CA_DOC_TABLE = policy_ca_table_name('data_policy_ca')
POLICY_CA_JURISDICTION_TABLE = policy_ca_table_name(
    'data_policy_jurisdiction'
)
POLICY_CA_ISSUING_BODY_TABLE = policy_ca_table_name('data_policy_issuing_body')
POLICY_CA_SOURCE_TABLE = policy_ca_table_name('data_policy_source')
POLICY_CA_CHUNK_BM25_INDEX = index_name(
    'data_policy_ca_chunks__content__bm25_idx'
)
POLICY_CA_DOC_BM25_INDEX = index_name(
    'data_policy_ca__title_description__field_aware_bm25_idx'
)
POLICY_CA_HYBRID_BM25_FIELDS = ['title', 'description']
POLICY_CA_HYBRID_BM25_FIELD_WEIGHTS = [2.0, 1.0]
POLICY_CA_HYBRID_VECTOR_CHUNK_CANDIDATE_K = 1000
POLICY_CA_HYBRID_BM25_CANDIDATE_K = 100
POLICY_CA_HYBRID_VECTOR_COMPONENT_SQL = hybrid_vector_component_sql(
    'scored.vector_distance',
    'scored.vector_sim',
)
POLICY_CA_HYBRID_BM25_COMPONENT_SQL = hybrid_bm25_component_sql(
    'scored.bm25_norm'
)
POLICY_CA_VECTOR_ONLY_SIM_SQL = (
    'GREATEST(\n'
    '                0.0::double precision,\n'
    '                1.0::double precision\n'
    '                    - (\n'
    '                        (\n'
    '                            docs.vector_distance::double precision\n'
    '                            * docs.vector_distance::double precision\n'
    '                        ) / 2.0::double precision\n'
    '                    )\n'
    '            )'
)
POLICY_CA_VECTOR_ONLY_COMPONENT_SQL = hybrid_vector_component_sql(
    'docs.vector_distance',
    POLICY_CA_VECTOR_ONLY_SIM_SQL,
)

logger = logging.getLogger(__name__)


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)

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


def _publish_date_as_date_sql(alias: str = 'd') -> str:
    column = f'{alias}.publish_date'
    year = f'(({column}) / 10000)::integer'
    month = f'((({column}) / 100) % 100)::integer'
    day = f'(({column}) % 100)::integer'
    return (
        f'CASE WHEN {column} IS NULL THEN NULL '
        f'ELSE make_date({year}, {month}, {day}) END'
    )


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

    return ' AND '.join(clauses) if clauses else 'TRUE', values


def _build_doc_filter_sql(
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
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    values: list[Any] = []

    exact_source_slugs = _normalize_strings(source_slugs)
    if exact_source_slugs:
        clauses.append('src.slug = ANY(%s)')
        values.append(exact_source_slugs)

    slug_like = _normalize_like(source_slug_like)
    if slug_like:
        clauses.append('src.slug LIKE %s')
        values.append(slug_like)

    normalized_instrument_types = _normalize_strings(instrument_types)
    if normalized_instrument_types:
        clauses.append('d.instrument::text = ANY(%s)')
        values.append(normalized_instrument_types)

    normalized_bindingness = _normalize_strings(bindingness)
    if normalized_bindingness:
        clauses.append('d.binding::text = ANY(%s)')
        values.append(normalized_bindingness)

    normalized_binding_scope = _normalize_strings(binding_scope)
    if normalized_binding_scope:
        clauses.append('d.binding_scope::text = ANY(%s)')
        values.append(normalized_binding_scope)

    normalized_doc_status = _normalize_strings(doc_status)
    if normalized_doc_status:
        clauses.append('d.status::text = ANY(%s)')
        values.append(normalized_doc_status)

    normalized_jurisdiction_codes = _normalize_strings(jurisdiction_codes)
    if normalized_jurisdiction_codes:
        clauses.append(
            '(j.code = ANY(%s) OR j.code_canonical = ANY(%s) '
            'OR j.code_aliases && %s::text[])'
        )
        values.extend([
            normalized_jurisdiction_codes,
            normalized_jurisdiction_codes,
            normalized_jurisdiction_codes,
        ])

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
    publish_date_expr = _publish_date_as_date_sql('d')
    if start_date:
        clauses.append(
            'coalesce(d.as_of_date, d.effective_from, '
            f'{publish_date_expr}, d.authored_at) >= %s'
        )
        values.append(start_date)
    if end_date:
        clauses.append(
            'coalesce(d.as_of_date, d.effective_from, '
            f'{publish_date_expr}, d.authored_at) <= %s'
        )
        values.append(end_date)

    return ' AND '.join(clauses) if clauses else 'TRUE', values


def _build_hybrid_query_text(keywords: list[str]) -> str:
    return ' '.join(normalize_keywords(keywords))


def template_hybrid_search_policy_ca(
    table_name: str,
    vector: Optional[str],
    keywords: list[str],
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
    final_k: int = SUB_QUERY_COUNT,
) -> tuple[str, tuple[Any, ...]]:
    # Keep the doc-level retrieval shape aligned with arXiv/PubMed:
    # chunk-level vector recall, doc-level lexical scoring, then one
    # unified fusion pass.
    del table_name
    chunk_filter_sql, chunk_filter_values = _build_filter_sql(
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
    doc_filter_sql, doc_filter_values = _build_doc_filter_sql(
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

    query_text = _build_hybrid_query_text(keywords)
    has_vector = bool(vector)
    has_bm25 = bool(query_text)
    limit = max(int(final_k or 0), 1)

    if has_vector and has_bm25:
        sql = f"""WITH params AS (
            SELECT
                %s::text AS bm25_query,
                %s::text[] AS field_names,
                %s::real[] AS field_weights,
                %s::int4 AS vector_chunk_candidate_k,
                %s::int4 AS bm25_candidate_k,
                %s::int4 AS final_k
        ),
        vector_chunk_candidates AS (
            SELECT
                c.id AS chunk_id,
                c.policy_ca_doc_id AS doc_id,
                c.source_slug,
                c.content,
                COALESCE(c.content_chars, length(c.content)) AS content_chars,
                c.ordinal,
                (c.vector <-> %s::vector::halfvec)::real AS vector_distance
            FROM {POLICY_CA_CHUNK_TABLE} AS c
            WHERE {chunk_filter_sql}
            ORDER BY c.vector <-> %s::vector::halfvec ASC
            LIMIT (SELECT vector_chunk_candidate_k FROM params)
        ),
        vector_chunk_ranked AS (
            SELECT
                v.*,
                ROW_NUMBER() OVER (
                    PARTITION BY v.doc_id
                    ORDER BY v.vector_distance ASC, v.chunk_id
                ) AS rn
            FROM vector_chunk_candidates AS v
        ),
        vector_doc_scores AS (
            SELECT
                doc_id,
                MIN(vector_distance) AS vector_distance,
                COUNT(*)::int AS matched_chunks
            FROM vector_chunk_candidates
            GROUP BY doc_id
        ),
        vector_doc_best_chunk AS (
            SELECT
                doc_id,
                chunk_id,
                source_slug,
                content,
                content_chars
            FROM vector_chunk_ranked
            WHERE rn = 1
        ),
        vector_doc_candidates AS (
            SELECT
                s.doc_id,
                s.vector_distance,
                s.matched_chunks,
                b.chunk_id AS top_chunk_id,
                b.source_slug AS source_slug,
                b.content AS top_chunk_content,
                b.content_chars AS top_chunk_chars
            FROM vector_doc_scores AS s
            JOIN vector_doc_best_chunk AS b
              ON b.doc_id = s.doc_id
        ),
        bm25_candidates AS (
            SELECT
                d.id AS doc_id,
                h.score AS title_description_bm25_score
            FROM params AS p
            CROSS JOIN LATERAL psql_bm25s_field_aware_query(
                '{POLICY_CA_DOC_BM25_INDEX}'::regclass,
                p.bm25_query,
                p.field_names,
                p.field_weights,
                p.bm25_candidate_k
            ) AS h
            JOIN {POLICY_CA_DOC_TABLE} AS d ON d.ctid = h.ctid
            LEFT JOIN {POLICY_CA_JURISDICTION_TABLE} AS j
                ON j.id = d.jurisdiction_id
            LEFT JOIN {POLICY_CA_ISSUING_BODY_TABLE} AS ib
                ON ib.id = d.issuing_body_id
            LEFT JOIN {POLICY_CA_SOURCE_TABLE} AS src
                ON src.id = d.origin_source_id
            WHERE {doc_filter_sql}
        ),
        candidate_pool AS (
            SELECT doc_id FROM vector_doc_candidates
            UNION
            SELECT doc_id FROM bm25_candidates
        ),
        filtered_docs AS (
            SELECT
                d.id AS doc_id,
                d.title AS doc_title,
                d.description,
                d.instrument::text AS instrument,
                d.binding::text AS bindingness,
                d.binding_scope::text AS binding_scope,
                d.canonical_citation,
                d.canonical_key,
                j.code AS jurisdiction_code,
                j.name AS jurisdiction_name,
                ib.id AS issuing_body_id,
                ib.name AS issuing_body,
                d.status::text AS doc_status,
                d.kind::text AS version_kind,
                d.authored_at,
                d.publish_date,
                {_publish_date_as_date_sql('d')} AS published_at,
                d.effective_from,
                d.effective_to,
                d.as_of_date,
                src.slug AS source_slug,
                src.homepage_url AS source_homepage
            FROM candidate_pool AS pool
            JOIN {POLICY_CA_DOC_TABLE} AS d ON d.id = pool.doc_id
            LEFT JOIN {POLICY_CA_JURISDICTION_TABLE} AS j
                ON j.id = d.jurisdiction_id
            LEFT JOIN {POLICY_CA_ISSUING_BODY_TABLE} AS ib
                ON ib.id = d.issuing_body_id
            LEFT JOIN {POLICY_CA_SOURCE_TABLE} AS src
                ON src.id = d.origin_source_id
            WHERE {doc_filter_sql}
        ),
        pool_max AS (
            SELECT COALESCE(
                MAX(b.title_description_bm25_score),
                0.0::real
            ) AS max_bm25_score
            FROM filtered_docs AS docs
            LEFT JOIN bm25_candidates AS b ON b.doc_id = docs.doc_id
        ),
        scored AS (
            SELECT
                docs.*,
                v.top_chunk_id,
                v.top_chunk_content,
                v.top_chunk_chars,
                v.matched_chunks,
                v.vector_distance,
                COALESCE(b.title_description_bm25_score, 0.0::real)
                    AS title_description_bm25_score,
                GREATEST(
                    0.0::double precision,
                    1.0::double precision
                        - (
                            (
                                v.vector_distance::double precision
                                * v.vector_distance::double precision
                            ) / 2.0::double precision
                        )
                ) AS vector_sim,
                CASE
                    WHEN max_scores.max_bm25_score > 0.0::real
                        THEN COALESCE(
                            b.title_description_bm25_score,
                            0.0::real
                        ) / max_scores.max_bm25_score
                    ELSE 0.0::real
                END AS bm25_norm
            FROM filtered_docs AS docs
            LEFT JOIN vector_doc_candidates AS v
                ON v.doc_id = docs.doc_id
            LEFT JOIN bm25_candidates AS b
                ON b.doc_id = docs.doc_id
            CROSS JOIN pool_max AS max_scores
        )
        SELECT
            scored.doc_id::text AS doc_id,
            scored.doc_title,
            scored.description,
            scored.source_slug,
            scored.instrument,
            scored.bindingness,
            scored.binding_scope,
            scored.canonical_citation,
            scored.canonical_key,
            scored.jurisdiction_code,
            scored.jurisdiction_name,
            scored.issuing_body_id::text AS issuing_body_id,
            scored.issuing_body,
            scored.doc_status,
            scored.version_kind,
            scored.authored_at,
            scored.publish_date,
            scored.published_at,
            scored.effective_from,
            scored.effective_to,
            scored.as_of_date,
            scored.source_homepage,
            scored.top_chunk_id::text AS top_chunk_id,
            scored.top_chunk_content,
            scored.top_chunk_chars,
            scored.matched_chunks,
            scored.vector_distance,
            scored.title_description_bm25_score,
            scored.vector_sim,
            scored.bm25_norm,
            (
                {POLICY_CA_HYBRID_VECTOR_COMPONENT_SQL}
                + {POLICY_CA_HYBRID_BM25_COMPONENT_SQL}
            ) AS fusion_score
        FROM scored
        ORDER BY fusion_score DESC, scored.doc_id
        LIMIT (SELECT final_k FROM params)"""
        values = (
            query_text,
            POLICY_CA_HYBRID_BM25_FIELDS,
            POLICY_CA_HYBRID_BM25_FIELD_WEIGHTS,
            POLICY_CA_HYBRID_VECTOR_CHUNK_CANDIDATE_K,
            POLICY_CA_HYBRID_BM25_CANDIDATE_K,
            limit,
            vector,
            *chunk_filter_values,
            vector,
            *doc_filter_values,
            *doc_filter_values,
        )
        return sql, values

    if has_bm25:
        sql = f"""WITH params AS (
            SELECT
                %s::text AS bm25_query,
                %s::text[] AS field_names,
                %s::real[] AS field_weights,
                %s::int4 AS bm25_candidate_k,
                %s::int4 AS final_k
        ),
        bm25_candidates AS (
            SELECT
                d.id AS doc_id,
                h.score AS title_description_bm25_score
            FROM params AS p
            CROSS JOIN LATERAL psql_bm25s_field_aware_query(
                '{POLICY_CA_DOC_BM25_INDEX}'::regclass,
                p.bm25_query,
                p.field_names,
                p.field_weights,
                p.bm25_candidate_k
            ) AS h
            JOIN {POLICY_CA_DOC_TABLE} AS d ON d.ctid = h.ctid
            LEFT JOIN {POLICY_CA_JURISDICTION_TABLE} AS j
                ON j.id = d.jurisdiction_id
            LEFT JOIN {POLICY_CA_ISSUING_BODY_TABLE} AS ib
                ON ib.id = d.issuing_body_id
            LEFT JOIN {POLICY_CA_SOURCE_TABLE} AS src
                ON src.id = d.origin_source_id
            WHERE {doc_filter_sql}
        ),
        filtered_docs AS (
            SELECT
                d.id AS doc_id,
                d.title AS doc_title,
                d.description,
                src.slug AS source_slug,
                d.instrument::text AS instrument,
                d.binding::text AS bindingness,
                d.binding_scope::text AS binding_scope,
                d.canonical_citation,
                d.canonical_key,
                j.code AS jurisdiction_code,
                j.name AS jurisdiction_name,
                ib.id AS issuing_body_id,
                ib.name AS issuing_body,
                d.status::text AS doc_status,
                d.kind::text AS version_kind,
                d.authored_at,
                d.publish_date,
                {_publish_date_as_date_sql('d')} AS published_at,
                d.effective_from,
                d.effective_to,
                d.as_of_date,
                src.homepage_url AS source_homepage,
                candidates.title_description_bm25_score
            FROM bm25_candidates AS candidates
            JOIN {POLICY_CA_DOC_TABLE} AS d ON d.id = candidates.doc_id
            LEFT JOIN {POLICY_CA_JURISDICTION_TABLE} AS j
                ON j.id = d.jurisdiction_id
            LEFT JOIN {POLICY_CA_ISSUING_BODY_TABLE} AS ib
                ON ib.id = d.issuing_body_id
            LEFT JOIN {POLICY_CA_SOURCE_TABLE} AS src
                ON src.id = d.origin_source_id
        ),
        pool_max AS (
            SELECT COALESCE(
                MAX(title_description_bm25_score),
                0.0::real
            ) AS max_bm25_score
            FROM filtered_docs
        )
        SELECT
            docs.doc_id::text AS doc_id,
            docs.doc_title,
            docs.description,
            docs.source_slug,
            docs.instrument,
            docs.bindingness,
            docs.binding_scope,
            docs.canonical_citation,
            docs.canonical_key,
            docs.jurisdiction_code,
            docs.jurisdiction_name,
            docs.issuing_body_id::text AS issuing_body_id,
            docs.issuing_body,
            docs.doc_status,
            docs.version_kind,
            docs.authored_at,
            docs.publish_date,
            docs.published_at,
            docs.effective_from,
            docs.effective_to,
            docs.as_of_date,
            docs.source_homepage,
            NULL::text AS top_chunk_id,
            NULL::text AS top_chunk_content,
            NULL::integer AS top_chunk_chars,
            NULL::int4 AS matched_chunks,
            NULL::real AS vector_distance,
            docs.title_description_bm25_score,
            0.0::double precision AS vector_sim,
            CASE
                WHEN max_scores.max_bm25_score > 0.0::real
                    THEN docs.title_description_bm25_score
                        / max_scores.max_bm25_score
                ELSE 0.0::real
            END AS bm25_norm,
            {POLICY_CA_HYBRID_BM25_COMPONENT_SQL} AS fusion_score
        FROM filtered_docs AS docs
        CROSS JOIN pool_max AS max_scores
        ORDER BY fusion_score DESC, docs.doc_id
        LIMIT (SELECT final_k FROM params)"""
        values = (
            query_text,
            POLICY_CA_HYBRID_BM25_FIELDS,
            POLICY_CA_HYBRID_BM25_FIELD_WEIGHTS,
            POLICY_CA_HYBRID_BM25_CANDIDATE_K,
            limit,
        )
        return sql, values

    if has_vector:
        sql = f"""WITH params AS (
            SELECT
                %s::int4 AS vector_chunk_candidate_k,
                %s::int4 AS final_k
        ),
        vector_chunk_candidates AS (
            SELECT
                c.id AS chunk_id,
                c.policy_ca_doc_id AS doc_id,
                c.source_slug,
                c.content,
                COALESCE(c.content_chars, length(c.content)) AS content_chars,
                c.ordinal,
                (c.vector <-> %s::vector::halfvec)::real AS vector_distance
            FROM {POLICY_CA_CHUNK_TABLE} AS c
            WHERE {chunk_filter_sql}
            ORDER BY c.vector <-> %s::vector::halfvec ASC
            LIMIT (SELECT vector_chunk_candidate_k FROM params)
        ),
        vector_chunk_ranked AS (
            SELECT
                v.*,
                ROW_NUMBER() OVER (
                    PARTITION BY v.doc_id
                    ORDER BY v.vector_distance ASC, v.chunk_id
                ) AS rn
            FROM vector_chunk_candidates AS v
        ),
        vector_doc_scores AS (
            SELECT
                doc_id,
                MIN(vector_distance) AS vector_distance,
                COUNT(*)::int AS matched_chunks
            FROM vector_chunk_candidates
            GROUP BY doc_id
        ),
        vector_doc_best_chunk AS (
            SELECT
                doc_id,
                chunk_id,
                source_slug,
                content,
                content_chars
            FROM vector_chunk_ranked
            WHERE rn = 1
        ),
        filtered_docs AS (
            SELECT
                d.id AS doc_id,
                d.title AS doc_title,
                d.description,
                b.source_slug,
                d.instrument::text AS instrument,
                d.binding::text AS bindingness,
                d.binding_scope::text AS binding_scope,
                d.canonical_citation,
                d.canonical_key,
                j.code AS jurisdiction_code,
                j.name AS jurisdiction_name,
                ib.id AS issuing_body_id,
                ib.name AS issuing_body,
                d.status::text AS doc_status,
                d.kind::text AS version_kind,
                d.authored_at,
                d.publish_date,
                {_publish_date_as_date_sql('d')} AS published_at,
                d.effective_from,
                d.effective_to,
                d.as_of_date,
                src.homepage_url AS source_homepage,
                b.chunk_id AS top_chunk_id,
                b.content AS top_chunk_content,
                b.content_chars AS top_chunk_chars,
                s.matched_chunks,
                s.vector_distance
            FROM vector_doc_scores AS s
            JOIN vector_doc_best_chunk AS b ON b.doc_id = s.doc_id
            JOIN {POLICY_CA_DOC_TABLE} AS d ON d.id = s.doc_id
            LEFT JOIN {POLICY_CA_JURISDICTION_TABLE} AS j
                ON j.id = d.jurisdiction_id
            LEFT JOIN {POLICY_CA_ISSUING_BODY_TABLE} AS ib
                ON ib.id = d.issuing_body_id
            LEFT JOIN {POLICY_CA_SOURCE_TABLE} AS src
                ON src.id = d.origin_source_id
            WHERE {doc_filter_sql}
        )
        SELECT
            docs.doc_id::text AS doc_id,
            docs.doc_title,
            docs.description,
            docs.source_slug,
            docs.instrument,
            docs.bindingness,
            docs.binding_scope,
            docs.canonical_citation,
            docs.canonical_key,
            docs.jurisdiction_code,
            docs.jurisdiction_name,
            docs.issuing_body_id::text AS issuing_body_id,
            docs.issuing_body,
            docs.doc_status,
            docs.version_kind,
            docs.authored_at,
            docs.publish_date,
            docs.published_at,
            docs.effective_from,
            docs.effective_to,
            docs.as_of_date,
            docs.source_homepage,
            docs.top_chunk_id::text AS top_chunk_id,
            docs.top_chunk_content,
            docs.top_chunk_chars,
            docs.matched_chunks,
            docs.vector_distance,
            0.0::real AS title_description_bm25_score,
            {POLICY_CA_VECTOR_ONLY_SIM_SQL} AS vector_sim,
            0.0::real AS bm25_norm,
            {POLICY_CA_VECTOR_ONLY_COMPONENT_SQL} AS fusion_score
        FROM filtered_docs AS docs
        ORDER BY fusion_score DESC, docs.doc_id
        LIMIT (SELECT final_k FROM params)"""
        values = (
            POLICY_CA_HYBRID_VECTOR_CHUNK_CANDIDATE_K,
            limit,
            vector,
            *chunk_filter_values,
            vector,
            *doc_filter_values,
        )
        return sql, values

    sql = f"""SELECT
        d.id::text AS doc_id,
        d.title AS doc_title,
        d.description,
        src.slug AS source_slug,
        d.instrument::text AS instrument,
        d.binding::text AS bindingness,
        d.binding_scope::text AS binding_scope,
        d.canonical_citation,
        d.canonical_key,
        j.code AS jurisdiction_code,
        j.name AS jurisdiction_name,
        ib.id::text AS issuing_body_id,
        ib.name AS issuing_body,
        d.status::text AS doc_status,
        d.kind::text AS version_kind,
        d.authored_at,
        d.publish_date,
        {_publish_date_as_date_sql('d')} AS published_at,
        d.effective_from,
        d.effective_to,
        d.as_of_date,
        src.homepage_url AS source_homepage,
        NULL::text AS top_chunk_id,
        NULL::text AS top_chunk_content,
        NULL::integer AS top_chunk_chars,
        NULL::int4 AS matched_chunks,
        NULL::real AS vector_distance,
        0.0::real AS title_description_bm25_score,
        0.0::double precision AS vector_sim,
        0.0::real AS bm25_norm,
        0.0::double precision AS fusion_score
    FROM {POLICY_CA_DOC_TABLE} AS d
    LEFT JOIN {POLICY_CA_JURISDICTION_TABLE} AS j
        ON j.id = d.jurisdiction_id
    LEFT JOIN {POLICY_CA_ISSUING_BODY_TABLE} AS ib
        ON ib.id = d.issuing_body_id
    LEFT JOIN {POLICY_CA_SOURCE_TABLE} AS src
        ON src.id = d.origin_source_id
    WHERE {doc_filter_sql}
    ORDER BY coalesce(
        d.as_of_date,
        d.effective_from,
        {_publish_date_as_date_sql('d')},
        d.authored_at
    ) DESC NULLS LAST, d.id DESC
    LIMIT %s"""
    values = (*doc_filter_values, limit)
    return sql, values


def _build_url_source(meta: dict[str, Any]) -> str:
    url = meta.get('source_homepage')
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
    doc_id = str(meta.get('doc_id') or '').strip()
    chunk_id = str(
        meta.get('top_chunk_id') or meta.get('chunk_id') or ''
    ).strip()
    item_id = str(meta.get('id') or '').strip()
    if not item_id:
        if doc_id:
            item_id = f'policy:us-ca:{doc_id}'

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
        'policy_ca_doc_id': doc_id,
        'doc_id': doc_id,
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
        'publish_date': meta.get('publish_date'),
        'published_at': _to_iso(meta.get('published_at')),
        'effective_from': _to_iso(meta.get('effective_from')),
        'effective_to': _to_iso(meta.get('effective_to')),
        'as_of_date': _to_iso(meta.get('as_of_date')),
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


async def _resolve_policy_ca_doc_id(identifier: str) -> Optional[str]:
    source, id_type, id_value = parse_identifier(identifier)
    if source != POLICY_CA:
        raise ValueError(f'Unsupported identifier source: {source}')

    if id_type == 'doc_id':
        sql = f"""
            SELECT id::text AS doc_id
            FROM {POLICY_CA_DOC_TABLE}
            WHERE id = %s::uuid
            LIMIT 1
        """
        rows = await execute_query(sql, (str(id_value),), access_mode='read')
        if not rows:
            return None
        return rows[0].get('doc_id')

    sql = f"""
        SELECT policy_ca_doc_id::text AS doc_id
        FROM {POLICY_CA_CHUNK_TABLE}
        WHERE id = %s::uuid
        LIMIT 1
    """
    rows = await execute_query(sql, (str(id_value),), access_mode='read')
    if not rows:
        return None
    return rows[0].get('doc_id')


async def _fetch_policy_ca_document(
    doc_id: str,
    *,
    include_text_content: bool = False,
) -> Optional[dict[str, Any]]:
    text_content_select = (
        'd.text_content' if include_text_content else 'NULL::text AS text_content'
    )
    sql = f"""
        SELECT d.id::text AS doc_id,
               d.title AS doc_title,
               d.instrument::text AS instrument,
               d.binding::text AS bindingness,
               d.binding_scope::text AS binding_scope,
               d.canonical_citation,
               d.canonical_key,
               j.code AS jurisdiction_code,
               j.name AS jurisdiction_name,
               ib.id::text AS issuing_body_id,
               ib.name AS issuing_body,
               d.status::text AS doc_status,
               d.kind::text AS version_kind,
               d.authored_at,
               d.publish_date,
               {_publish_date_as_date_sql('d')} AS published_at,
               d.effective_from,
               d.effective_to,
               d.as_of_date,
               fc.chunk_id,
               fc.source_slug,
               fc.content AS chunk_content,
               fc.content_chars,
               src.homepage_url AS source_homepage,
               {text_content_select}
        FROM {POLICY_CA_DOC_TABLE} AS d
        LEFT JOIN {POLICY_CA_JURISDICTION_TABLE} AS j ON j.id = d.jurisdiction_id
        LEFT JOIN {POLICY_CA_ISSUING_BODY_TABLE} AS ib ON ib.id = d.issuing_body_id
        LEFT JOIN LATERAL (
            SELECT c.id::text AS chunk_id,
                   c.source_slug,
                   c.content,
                   COALESCE(c.content_chars, length(c.content)) AS content_chars
            FROM {POLICY_CA_CHUNK_TABLE} AS c
            WHERE c.policy_ca_doc_id = d.id
            ORDER BY c.ordinal
            LIMIT 1
        ) AS fc ON TRUE
        LEFT JOIN {POLICY_CA_SOURCE_TABLE} AS src ON src.slug = fc.source_slug
        WHERE d.id = %s::uuid
        LIMIT 1
    """
    rows = await execute_query(sql, (doc_id,), access_mode='read')
    return rows[0] if rows else None


async def _fetch_policy_ca_chunks(
    doc_id: str,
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
        WHERE c.policy_ca_doc_id = %s::uuid
        ORDER BY c.ordinal
    """
    values: list[Any] = [doc_id]
    if limit and limit > 0:
        sql += ' LIMIT %s'
        values.append(limit)
    return await execute_query(sql, tuple(values), access_mode='read')


async def _fetch_policy_ca_chunk(chunk_id: str) -> Optional[dict[str, Any]]:
    sql = f"""
        SELECT c.id::text AS chunk_id,
               c.policy_ca_doc_id::text AS doc_id,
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


def build_policy_ca_markdown(document: dict[str, Any]) -> str:
    doc_id = document.get('doc_id') or ''
    title = (
        document.get('doc_title')
        or document.get('canonical_citation')
        or document.get('canonical_key')
        or doc_id
    )
    lines = [f'# {title}', '']

    lines.extend([
        '## Metadata',
        f'- ID: policy:us-ca:{doc_id}' if doc_id else '',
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

    doc_id = str(id_value)
    target_chunk: Optional[dict[str, Any]] = None
    if id_type == 'chunk_id':
        target_chunk = await _fetch_policy_ca_chunk(str(id_value))
        doc_id = (
            str(target_chunk.get('doc_id'))
            if target_chunk and target_chunk.get('doc_id')
            else ''
        )
    if not doc_id:
        return None

    raw = await _fetch_policy_ca_document(doc_id, include_text_content=False)
    if not raw:
        return None

    raw['id'] = f'policy:us-ca:{doc_id}'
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
    doc_id = await _resolve_policy_ca_doc_id(identifier)
    if not doc_id:
        return None, None

    document = await _fetch_policy_ca_document(
        doc_id,
        include_text_content=True,
    )
    if not document:
        return None, None

    markdown = build_policy_ca_markdown(document)
    if fast and len(markdown) > 12000:
        markdown = markdown[:12000] + '\n\n...'
    return None, markdown


async def get_policy_ca_knowledge_cutoff_date() -> Optional[str]:
    sql = f"""
        SELECT MAX(
            coalesce(
                as_of_date,
                effective_from,
                {_publish_date_as_date_sql(POLICY_CA_DOC_TABLE)},
                authored_at
            )
        ) AS cutoff
        FROM {POLICY_CA_DOC_TABLE}
    """
    rows = await execute_query(sql, (), access_mode='read')
    if not rows:
        return None
    return _to_iso(rows[0].get('cutoff'))


class QueryConfigurationPolicyCA(BaseModel):
    refine_query: bool = True
    rerank: bool = True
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

    parsed_query = None
    if isinstance(topic, dict) and ('sentences' in topic or 'keywords' in topic):
        parsed_query = {
            'sentences': topic.get('sentences', []),
            'keywords': topic.get('keywords', []),
        }

    if not isinstance(topic, str):
        topic = json.dumps(topic).replace('"', ' ').replace('{', ' ').replace(
            '}', ' '
        ).strip()

    if not parsed_query:
        parsed_query = {'sentences': [topic], 'keywords': [topic]}
        if config.refine_query:
            print('> Refining query...')
            try:
                refined_resp = await refine_query(topic)
                assert isinstance(refined_resp, dict)
                assert 'sentences' in refined_resp and 'keywords' in refined_resp
                parsed_query = refined_resp
            except Exception as exc:
                print(f'Error refining query: {exc}')
                print('Failed to refine query, using original topic.')

    parsed_query['sentences'] = parsed_query['sentences'][:MAX_SUBQUERY_COUNT]
    parsed_query['keywords'] = parsed_query['keywords'][:MAX_SUBQUERY_COUNT]
    print('Parsed query: ', parsed_query)

    query_vector = None
    if parsed_query['sentences']:
        try:
            query_vector = await text_encode(
                ', '.join(parsed_query['sentences']),
                query=True,
            )
        except Exception as exc:
            print(
                '⚠️ policy_ca vector embedding unavailable, '
                f'continuing with lexical retrieval only: {exc}'
            )
            query_vector = None

    bm25_keywords = list(parsed_query['keywords'] or [])
    if not query_vector and not bm25_keywords:
        bm25_keywords = list(parsed_query['sentences'] or [])

    rerank_input_limit = get_rerank_input_limit(max_results)
    sql, values = template_hybrid_search_policy_ca(
        POLICY_CA_DOC_TABLE,
        query_vector,
        bm25_keywords,
        source_slugs=config.source_slugs,
        source_slug_like=config.source_slug_like,
        instrument_types=config.instrument_types,
        bindingness=config.bindingness,
        binding_scope=config.binding_scope,
        doc_status=config.doc_status,
        jurisdiction_codes=config.jurisdiction_codes,
        issuing_body_ids=config.issuing_body_ids,
        issuing_body_names=config.issuing_body_names,
        date_range_start=config.date_range_start,
        date_range_end=config.date_range_end,
        min_chars=config.min_chars,
        final_k=rerank_input_limit,
    )
    if debug:
        print('[DEBUG] Hybrid SQL:')
        print(sql)
        print('[DEBUG] Hybrid SQL values:')
        print(values)
    rows = await execute_query(sql, values, access_mode='read')
    if not rows:
        print('> policy_ca retrieval produced no documents')
        return []

    candidate_documents: list[dict[str, Any]] = []
    for row in rows:
        normalized_row = _normalize_temporal_fields(row)
        doc_id = str(normalized_row.get('doc_id') or '').strip()
        if not doc_id:
            continue
        normalized_row['id'] = f'{POLICY_CA}:doc_id:{doc_id}'
        normalized_row['chunk_id'] = normalized_row.get('top_chunk_id')
        snippet_source = (
            normalized_row.get('top_chunk_content')
            or normalized_row.get('description')
            or ''
        )
        normalized_row['snippet'] = _format_snippet(
            snippet_source,
            config.snippet_chars,
        )
        candidate_documents.append(normalized_row)

    if not candidate_documents:
        print('> policy_ca retrieval produced no normalized documents')
        return []

    rerank_success = False
    if config.rerank and len(candidate_documents) > 1:
        print('> Reranking...')
        print('> Input size: ', len(candidate_documents))
        try:
            rerank_documents = [
                '\n'.join([
                    f"Title: {row.get('doc_title') or ''}",
                    f"Content: {(row.get('top_chunk_content') or row.get('description') or '')[:2048]}",
                ])
                for row in candidate_documents
            ]
            scores = await rerank(topic, rerank_documents)
            for idx, score in enumerate(scores):
                candidate_documents[idx]['rank_score'] = score
            rerank_success = True
        except Exception as exc:
            print(f'Error: {exc}')

    if not rerank_success:
        for row in candidate_documents:
            row['rank_score'] = row.get('fusion_score') or 0.0

    final_results = sorted(
        candidate_documents,
        key=lambda item: item.get('rank_score') or 0.0,
        reverse=True,
    )[:max_results]

    print(
        '> policy_ca retrieval summary: '
        f'candidate_documents={len(candidate_documents)}, '
        f'final_documents={len(final_results)}'
    )

    if final_results:
        await upsert_cache_async(query_cache_key, final_results, debug=debug)
    return pack_resp_for_agent(final_results, pack_policy_ca_meta)


async def query_policy_ca_tool(
    topic_descriptions: Optional[list[str]] = None,
    topic_keywords: Optional[list[str]] = None,
    max_results: int = MAX_RESULTS,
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
Query California policy documents with the unified SQL hybrid ranker.

Args:
    - topic_descriptions: Semantic descriptions for vector search.
    - topic_keywords: Keywords for BM25 search.
    - max_results: Max returned documents (default 20).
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
    # For in-document RAG, each chunk is the retrieval candidate.
    print(
        '> policy_ca chunk search: '
        f'document_id={document_id}, limit={limit}'
    )
    doc_id = await _resolve_policy_ca_doc_id(document_id)
    if not doc_id:
        print('> policy_ca chunk search: document not found')
        raise LookupError('Document not found')
    if limit <= 0:
        return []

    query_embeddings = None
    try:
        query_embeddings = await text_encode([topic_or_keyword], query=True)
    except Exception as exc:
        print(
            '⚠️ policy_ca in-document vector lookup unavailable, '
            f'continuing with lexical scoring only: {exc}'
        )
    rerank_input_limit = get_rerank_input_limit(limit)
    rows = await query_hybrid_chunks_in_document(
        table_name=POLICY_CA_CHUNK_TABLE,
        bm25_index_name=POLICY_CA_CHUNK_BM25_INDEX,
        document_filter_sql='{alias}.policy_ca_doc_id = %s::uuid',
        candidate_id_column='id',
        order_column='ordinal',
        query_vector=query_embeddings[0] if query_embeddings else None,
        topic_or_keyword=topic_or_keyword,
        document_id_value=doc_id,
        limit=rerank_input_limit,
        vector_candidate_k=rerank_input_limit,
        bm25_candidate_k=rerank_input_limit,
    )
    print(f'> policy_ca chunk search hybrid hits: {len(rows)}')
    if len(rows) <= 1:
        return rows[:limit]
    try:
        scores = await rerank(
            topic_or_keyword,
            [row[:1536] for row in rows],
        )
        ranked = sorted(
            zip(rows, scores),
            key=lambda item: item[1],
            reverse=True,
        )
        return [row for row, _ in ranked[:limit]]
    except Exception as exc:
        print(f'⚠️ policy_ca chunk rerank unavailable: {exc}')
        return rows[:limit]


__all__ = [
    'POLICY_CA',
    'QueryConfigurationPolicyCA',
    'build_policy_ca_markdown',
    'get_policy_ca_knowledge_cutoff_date',
    'get_policy_ca_markdown_content',
    'get_policy_ca_meta_by_id',
    'pack_policy_ca_meta',
    'query_policy_ca',
    'query_policy_ca_chunks_in_document',
    'query_policy_ca_tool',
]
