import json
import logging
from datetime import date
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict

from lib.db import SUB_QUERY_COUNT, execute_query
from lib.embedding import text_encode
from lib.llm import refine_query
from lib.reranker import (
    get_rerank_input_limit,
    rerank,
)
from lib.retrieval import (
    DEFAULT_RESULTS,
    HYBRID_BM25_WEIGHT,
    HYBRID_VECTOR_CONF_FULL_DISTANCE,
    HYBRID_VECTOR_CONF_ZERO_DISTANCE,
    hybrid_vector_component,
    MAX_RESULTS,
    MAX_SUBQUERY_COUNT,
    get_public_base_url,
    pack_resp_for_agent,
    parse_identifier,
    query_cache_async,
    upsert_cache_async,
)
from lib.db import index_name, table_name
from lib.sql import (
    build_fetch_policy_ca_chunks_sql,
    build_fetch_policy_ca_document_sql,
    build_hybrid_search_policy_ca_sql,
    build_policy_ca_knowledge_cutoff_sql,
    build_policy_document_prior_penalty_sql,
    build_policy_publish_date_as_date_sql,
    build_resolve_policy_ca_doc_id_sql,
    hybrid_bm25_component_sql,
    hybrid_vector_component_sql,
    query_hybrid_chunks_in_document,
)

policy_ca_table_name = table_name
policy_ca_table = policy_ca_table_name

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
POLICY_CA_HYBRID_VECTOR_CHUNK_CANDIDATE_K = 300
POLICY_CA_HYBRID_BM25_CANDIDATE_K = 100
POLICY_CA_HYBRID_VECTOR_COMPONENT_SQL = hybrid_vector_component_sql(
    'scored.vector_distance',
    'scored.vector_sim',
    full_distance=HYBRID_VECTOR_CONF_FULL_DISTANCE,
    zero_distance=HYBRID_VECTOR_CONF_ZERO_DISTANCE,
)
POLICY_CA_HYBRID_BM25_COMPONENT_SQL = hybrid_bm25_component_sql(
    'scored.bm25_norm',
    weight=HYBRID_BM25_WEIGHT,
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
    full_distance=HYBRID_VECTOR_CONF_FULL_DISTANCE,
    zero_distance=HYBRID_VECTOR_CONF_ZERO_DISTANCE,
)

logger = logging.getLogger(__name__)


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)

DEFAULT_SNIPPET_CHARS = 280
POLICY_CA_ANALYSIS_PRIOR_PENALTY = 0.12
POLICY_CA_PDF_TITLE_PRIOR_PENALTY = 0.18
POLICY_CA_PRINT_PDF_TITLE_PRIOR_PENALTY = 0.22
POLICY_CA_REGULATION_SHELL_PRIOR_PENALTY = 0.18
POLICY_CA_OAG_COMMA_PDF_PRIOR_PENALTY = 0.06
POLICY_CA_LAO_PRINT_VERSION_PRIOR_PENALTY = 0.16
POLICY_CA_AUDITOR_FULL_REPORT_PRIOR_PENALTY = 0.14
POLICY_CA_DOCX_TITLE_PRIOR_PENALTY = 0.18
POLICY_CA_LAO_PAREN_PDF_PRIOR_PENALTY = 0.08
POLICY_CA_LANGUAGE_SHELL_PRIOR_PENALTY = 0.18


def _publish_date_as_date_sql(alias: str = 'd') -> str:
    return build_policy_publish_date_as_date_sql(alias)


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


def _policy_ca_document_prior_penalty_sql(alias: str = 'docs') -> str:
    return build_policy_document_prior_penalty_sql(
        alias=alias,
        analysis_prior_penalty=POLICY_CA_ANALYSIS_PRIOR_PENALTY,
        pdf_title_prior_penalty=POLICY_CA_PDF_TITLE_PRIOR_PENALTY,
        print_pdf_title_prior_penalty=(
            POLICY_CA_PRINT_PDF_TITLE_PRIOR_PENALTY
        ),
        docx_title_prior_penalty=POLICY_CA_DOCX_TITLE_PRIOR_PENALTY,
        language_shell_prior_penalty=POLICY_CA_LANGUAGE_SHELL_PRIOR_PENALTY,
        lao_print_version_prior_penalty=(
            POLICY_CA_LAO_PRINT_VERSION_PRIOR_PENALTY
        ),
        lao_paren_pdf_prior_penalty=POLICY_CA_LAO_PAREN_PDF_PRIOR_PENALTY,
        auditor_full_report_prior_penalty=(
            POLICY_CA_AUDITOR_FULL_REPORT_PRIOR_PENALTY
        ),
        regulation_shell_prior_penalty=(
            POLICY_CA_REGULATION_SHELL_PRIOR_PENALTY
        ),
        oag_comma_pdf_prior_penalty=(
            POLICY_CA_OAG_COMMA_PDF_PRIOR_PENALTY
        ),
    )

def template_hybrid_search_policy_ca(
    table_name: str,
    vector: Optional[str],
    keywords: list[str],
    final_k: int = SUB_QUERY_COUNT,
) -> tuple[str, tuple[Any, ...]]:
    del table_name
    return build_hybrid_search_policy_ca_sql(
        doc_table=POLICY_CA_DOC_TABLE,
        chunk_table=POLICY_CA_CHUNK_TABLE,
        jurisdiction_table=POLICY_CA_JURISDICTION_TABLE,
        issuing_body_table=POLICY_CA_ISSUING_BODY_TABLE,
        source_table=POLICY_CA_SOURCE_TABLE,
        doc_bm25_index=POLICY_CA_DOC_BM25_INDEX,
        bm25_fields=POLICY_CA_HYBRID_BM25_FIELDS,
        bm25_field_weights=POLICY_CA_HYBRID_BM25_FIELD_WEIGHTS,
        vector_chunk_candidate_k=POLICY_CA_HYBRID_VECTOR_CHUNK_CANDIDATE_K,
        bm25_candidate_k=POLICY_CA_HYBRID_BM25_CANDIDATE_K,
        hybrid_vector_component_sql=POLICY_CA_HYBRID_VECTOR_COMPONENT_SQL,
        hybrid_bm25_component_sql=POLICY_CA_HYBRID_BM25_COMPONENT_SQL,
        vector_only_sim_sql=POLICY_CA_VECTOR_ONLY_SIM_SQL,
        vector_only_component_sql=POLICY_CA_VECTOR_ONLY_COMPONENT_SQL,
        published_at_sql=_publish_date_as_date_sql('d'),
        document_prior_penalty_sql=_policy_ca_document_prior_penalty_sql(
            'docs'
        ),
        vector=vector,
        keywords=keywords,
        final_k=final_k,
    )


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
    item_id = f'policy:us-ca:{doc_id}' if doc_id else ''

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
        sql = build_resolve_policy_ca_doc_id_sql(
            doc_table=POLICY_CA_DOC_TABLE,
            chunk_table=POLICY_CA_CHUNK_TABLE,
            by_doc_id=True,
        )
        rows = await execute_query(sql, (str(id_value),), access_mode='read')
        if not rows:
            return None
        return rows[0].get('doc_id')

    sql = build_resolve_policy_ca_doc_id_sql(
        doc_table=POLICY_CA_DOC_TABLE,
        chunk_table=POLICY_CA_CHUNK_TABLE,
        by_doc_id=False,
    )
    rows = await execute_query(sql, (str(id_value),), access_mode='read')
    if not rows:
        return None
    return rows[0].get('doc_id')


async def _fetch_policy_ca_document(
    doc_id: str,
    *,
    include_text_content: bool = False,
) -> Optional[dict[str, Any]]:
    sql = build_fetch_policy_ca_document_sql(
        doc_table=POLICY_CA_DOC_TABLE,
        jurisdiction_table=POLICY_CA_JURISDICTION_TABLE,
        issuing_body_table=POLICY_CA_ISSUING_BODY_TABLE,
        chunk_table=POLICY_CA_CHUNK_TABLE,
        source_table=POLICY_CA_SOURCE_TABLE,
        published_at_sql=_publish_date_as_date_sql('d'),
        include_text_content=include_text_content,
    )
    rows = await execute_query(sql, (doc_id,), access_mode='read')
    return rows[0] if rows else None


async def _fetch_policy_ca_chunks(
    doc_id: str,
    *,
    limit: Optional[int] = None,
) -> list[dict[str, Any]]:
    sql = build_fetch_policy_ca_chunks_sql(
        chunk_table=POLICY_CA_CHUNK_TABLE,
        limit=limit,
    )
    values: list[Any] = [doc_id]
    if limit and limit > 0:
        values.append(limit)
    return await execute_query(sql, tuple(values), access_mode='read')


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
    if not doc_id:
        return None

    raw = await _fetch_policy_ca_document(doc_id, include_text_content=False)
    if not raw:
        return None

    raw['id'] = f'policy:us-ca:{doc_id}'
    raw['top_chunk_id'] = raw.get('chunk_id')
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
    sql = build_policy_ca_knowledge_cutoff_sql(
        doc_table=POLICY_CA_DOC_TABLE,
        published_at_sql=_publish_date_as_date_sql(POLICY_CA_DOC_TABLE),
    )
    rows = await execute_query(sql, (), access_mode='read')
    if not rows:
        return None
    return _to_iso(rows[0].get('cutoff'))


class QueryConfigurationPolicyCA(BaseModel):
    refine_query: bool = False
    rerank: bool = False
    snippet_chars: int = DEFAULT_SNIPPET_CHARS
    refresh: bool = False
    model_config = ConfigDict(
        json_schema_extra={
            'example': {
                'refine_query': False,
                'rerank': False,
                'snippet_chars': 280,
                'refresh': False,
            }
        }
    )


async def query_policy_ca(
    topic,
    max_results: int = DEFAULT_RESULTS,
    config: QueryConfigurationPolicyCA | dict | None = None,
    agent_request: bool = False,
    debug: bool = False,
):
    print('QUERY POLICY_CA: Input ============================================')
    if config is None:
        config = QueryConfigurationPolicyCA()
    elif isinstance(config, dict):
        config = QueryConfigurationPolicyCA(**config)
    else:
        config = config.model_copy(deep=True)
    print(topic, max_results, config)

    max_results = min(max_results, MAX_RESULTS)
    if agent_request:
        print('🤖  Call from agent request.')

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
        normalized_row['id'] = f'policy:us-ca:{doc_id}'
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
    query: str,
    max_results: int,
):
    """
Search California policy documents using a natural-language query.

Args:
    query: The user intent or search request as plain text.
    max_results: Maximum number of documents to return.

Returns:
    List of unified policy document metadata.
    """

    config = QueryConfigurationPolicyCA(
        refine_query=False,
        rerank=True,
    )

    try:
        return await query_policy_ca(
            query,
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
        vector_conf_full_distance=HYBRID_VECTOR_CONF_FULL_DISTANCE,
        vector_conf_zero_distance=HYBRID_VECTOR_CONF_ZERO_DISTANCE,
        bm25_weight=HYBRID_BM25_WEIGHT,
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
