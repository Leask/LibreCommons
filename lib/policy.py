import asyncio
import logging
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict
from pydantic.json_schema import SkipJsonSchema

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
    get_public_base_url,
    normalize_topic_items,
    pack_document_meta,
    pack_resp_for_agent,
    parse_identifier,
    query_cache_async,
    topic_query_text,
    upsert_cache_async,
)
from lib.db import index_name, table_name
from lib.sql import (
    build_fetch_policy_chunks_sql,
    build_fetch_policy_document_sql,
    build_hybrid_search_policy_sql,
    build_policy_knowledge_cutoff_sql,
    build_policy_document_prior_penalty_sql,
    build_policy_publish_date_as_date_sql,
    build_resolve_policy_doc_id_sql,
    hybrid_bm25_component_sql,
    hybrid_vector_component_sql,
    query_hybrid_chunks_in_document,
)

policy_table_name = table_name
policy_table = policy_table_name

POLICY = 'policy'
POLICY_JURISDICTION_TABLE = policy_table_name(
    'data_policy_jurisdiction'
)
POLICY_ISSUING_BODY_TABLE = policy_table_name('data_policy_issuing_body')
POLICY_SOURCE_TABLE = policy_table_name('data_policy_source')


@dataclass(frozen=True)
class PolicyCorpusConfig:
    key: str
    public_code: str
    display_name: str
    doc_table: str
    chunk_table: str
    chunk_doc_id_column: str
    chunk_bm25_index: str
    doc_bm25_index: str


POLICY_CA_CONFIG = PolicyCorpusConfig(
    key='ca',
    public_code='US-CA',
    display_name='California',
    doc_table=policy_table_name('data_policy_ca'),
    chunk_table=policy_table_name('data_policy_ca_chunks'),
    chunk_doc_id_column='policy_ca_doc_id',
    chunk_bm25_index=index_name('data_policy_ca_chunks__content__bm25_idx'),
    doc_bm25_index=index_name(
        'data_policy_ca__title_description__field_aware_bm25_idx'
    ),
)
POLICY_TX_CONFIG = PolicyCorpusConfig(
    key='tx',
    public_code='US-TX',
    display_name='Texas',
    doc_table=policy_table_name('data_policy_tx'),
    chunk_table=policy_table_name('data_policy_tx_chunks'),
    chunk_doc_id_column='policy_tx_doc_id',
    chunk_bm25_index=index_name('data_policy_tx_chunks__content__bm25_idx'),
    doc_bm25_index=index_name(
        'data_policy_tx__title_description__field_aware_bm25_idx'
    ),
)
POLICY_WA_CONFIG = PolicyCorpusConfig(
    key='wa',
    public_code='US-WA',
    display_name='Washington',
    doc_table=policy_table_name('data_policy_wa'),
    chunk_table=policy_table_name('data_policy_wa_chunks'),
    chunk_doc_id_column='policy_wa_doc_id',
    chunk_bm25_index=index_name('data_policy_wa_chunks__content__bm25_idx'),
    doc_bm25_index=index_name(
        'data_policy_wa__title_description__field_aware_bm25_idx'
    ),
)
POLICY_CORPORA: tuple[PolicyCorpusConfig, ...] = (
    POLICY_CA_CONFIG,
    POLICY_TX_CONFIG,
    POLICY_WA_CONFIG,
)
POLICY_CORPORA_BY_CODE = {
    corpus.public_code.lower(): corpus
    for corpus in POLICY_CORPORA
}
POLICY_CORPORA_BY_KEY = {
    corpus.key.lower(): corpus
    for corpus in POLICY_CORPORA
}
POLICY_CORPUS_CODES = tuple(corpus.public_code for corpus in POLICY_CORPORA)


class PolicyJurisdiction(StrEnum):
    US_CA = 'US-CA'
    US_TX = 'US-TX'
    US_WA = 'US-WA'

    @classmethod
    def _missing_(cls, value: object):
        raw = str(value or '').strip()
        if not raw:
            return None
        if raw.lower().startswith('policy:'):
            parts = raw.split(':', 2)
            if len(parts) >= 2:
                raw = parts[1]
        key = raw.strip().replace('_', '-').lower()
        return {
            'ca': cls.US_CA,
            'tx': cls.US_TX,
            'wa': cls.US_WA,
            'us-ca': cls.US_CA,
            'us-tx': cls.US_TX,
            'us-wa': cls.US_WA,
        }.get(key)


POLICY_HYBRID_BM25_FIELDS = ['title', 'description']
POLICY_HYBRID_BM25_FIELD_WEIGHTS = [2.0, 1.0]
POLICY_HYBRID_VECTOR_CHUNK_CANDIDATE_K = 300
POLICY_HYBRID_BM25_CANDIDATE_K = 100
POLICY_HYBRID_VECTOR_COMPONENT_SQL = hybrid_vector_component_sql(
    'scored.vector_distance',
    'scored.vector_sim',
    full_distance=HYBRID_VECTOR_CONF_FULL_DISTANCE,
    zero_distance=HYBRID_VECTOR_CONF_ZERO_DISTANCE,
)
POLICY_HYBRID_BM25_COMPONENT_SQL = hybrid_bm25_component_sql(
    'scored.bm25_norm',
    weight=HYBRID_BM25_WEIGHT,
)
POLICY_VECTOR_ONLY_SIM_SQL = (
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
POLICY_VECTOR_ONLY_COMPONENT_SQL = hybrid_vector_component_sql(
    'docs.vector_distance',
    POLICY_VECTOR_ONLY_SIM_SQL,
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
POLICY_ANALYSIS_PRIOR_PENALTY = 0.12
POLICY_PDF_TITLE_PRIOR_PENALTY = 0.18
POLICY_PRINT_PDF_TITLE_PRIOR_PENALTY = 0.22
POLICY_REGULATION_SHELL_PRIOR_PENALTY = 0.18
POLICY_OAG_COMMA_PDF_PRIOR_PENALTY = 0.06
POLICY_LAO_PRINT_VERSION_PRIOR_PENALTY = 0.16
POLICY_AUDITOR_FULL_REPORT_PRIOR_PENALTY = 0.14
POLICY_DOCX_TITLE_PRIOR_PENALTY = 0.18
POLICY_LAO_PAREN_PDF_PRIOR_PENALTY = 0.08
POLICY_LANGUAGE_SHELL_PRIOR_PENALTY = 0.18


def normalize_policy_jurisdiction(value: str | None) -> str | None:
    if value is None:
        return None
    raw = str(value or '').strip()
    if not raw:
        return None
    if raw.lower().startswith('policy:'):
        parts = raw.split(':', 2)
        if len(parts) >= 2:
            raw = parts[1]
    key = raw.strip().replace('_', '-').lower()
    if key in POLICY_CORPORA_BY_KEY:
        return POLICY_CORPORA_BY_KEY[key].public_code
    if key in POLICY_CORPORA_BY_CODE:
        return POLICY_CORPORA_BY_CODE[key].public_code
    raise ValueError(
        'Unsupported policy jurisdiction. Supported values: '
        f'{", ".join(POLICY_CORPUS_CODES)}'
    )


def _policy_config_for_jurisdiction(
    jurisdiction: str | None,
) -> PolicyCorpusConfig:
    code = normalize_policy_jurisdiction(jurisdiction) or 'US-CA'
    return POLICY_CORPORA_BY_CODE[code.lower()]


def policy_config_from_identifier(identifier: str) -> PolicyCorpusConfig:
    parts = str(identifier or '').split(':', 2)
    if len(parts) == 3 and parts[0].lower() == 'policy':
        return _policy_config_for_jurisdiction(parts[1])
    return POLICY_CA_CONFIG


def policy_public_id(doc_id: str, jurisdiction_code: str | None) -> str:
    code = normalize_policy_jurisdiction(jurisdiction_code) or 'US-CA'
    return f'Policy:{code}:{doc_id}'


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


def _policy_document_prior_penalty_sql(alias: str = 'docs') -> str:
    return build_policy_document_prior_penalty_sql(
        alias=alias,
        analysis_prior_penalty=POLICY_ANALYSIS_PRIOR_PENALTY,
        pdf_title_prior_penalty=POLICY_PDF_TITLE_PRIOR_PENALTY,
        print_pdf_title_prior_penalty=(
            POLICY_PRINT_PDF_TITLE_PRIOR_PENALTY
        ),
        docx_title_prior_penalty=POLICY_DOCX_TITLE_PRIOR_PENALTY,
        language_shell_prior_penalty=POLICY_LANGUAGE_SHELL_PRIOR_PENALTY,
        lao_print_version_prior_penalty=(
            POLICY_LAO_PRINT_VERSION_PRIOR_PENALTY
        ),
        lao_paren_pdf_prior_penalty=POLICY_LAO_PAREN_PDF_PRIOR_PENALTY,
        auditor_full_report_prior_penalty=(
            POLICY_AUDITOR_FULL_REPORT_PRIOR_PENALTY
        ),
        regulation_shell_prior_penalty=(
            POLICY_REGULATION_SHELL_PRIOR_PENALTY
        ),
        oag_comma_pdf_prior_penalty=(
            POLICY_OAG_COMMA_PDF_PRIOR_PENALTY
        ),
    )

def template_hybrid_search_policy(
    table_name: str,
    vector: Optional[str],
    keywords: list[str],
    final_k: int = SUB_QUERY_COUNT,
    *,
    corpus: PolicyCorpusConfig = POLICY_CA_CONFIG,
) -> tuple[str, tuple[Any, ...]]:
    del table_name
    return build_hybrid_search_policy_sql(
        doc_table=corpus.doc_table,
        chunk_table=corpus.chunk_table,
        chunk_doc_id_column=corpus.chunk_doc_id_column,
        jurisdiction_table=POLICY_JURISDICTION_TABLE,
        issuing_body_table=POLICY_ISSUING_BODY_TABLE,
        source_table=POLICY_SOURCE_TABLE,
        doc_bm25_index=corpus.doc_bm25_index,
        bm25_fields=POLICY_HYBRID_BM25_FIELDS,
        bm25_field_weights=POLICY_HYBRID_BM25_FIELD_WEIGHTS,
        vector_chunk_candidate_k=POLICY_HYBRID_VECTOR_CHUNK_CANDIDATE_K,
        bm25_candidate_k=POLICY_HYBRID_BM25_CANDIDATE_K,
        hybrid_vector_component_sql=POLICY_HYBRID_VECTOR_COMPONENT_SQL,
        hybrid_bm25_component_sql=POLICY_HYBRID_BM25_COMPONENT_SQL,
        vector_only_sim_sql=POLICY_VECTOR_ONLY_SIM_SQL,
        vector_only_component_sql=POLICY_VECTOR_ONLY_COMPONENT_SQL,
        published_at_sql=_publish_date_as_date_sql('d'),
        document_prior_penalty_sql=_policy_document_prior_penalty_sql(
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


def _select_publish_date(meta: dict[str, Any]) -> Optional[str]:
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


def pack_policy_meta(meta: dict[str, Any]) -> dict[str, Any]:
    meta = _normalize_temporal_fields(meta)
    doc_id = str(meta.get('doc_id') or '').strip()
    item_id = (
        policy_public_id(doc_id, meta.get('jurisdiction_code'))
        if doc_id else ''
    )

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
        'doc_id': doc_id,
        'jurisdiction_code': meta.get('jurisdiction_code'),
        'jurisdiction_name': meta.get('jurisdiction_name'),
        'source_slug': meta.get('source_slug'),
        'instrument': instrument,
        'bindingness': meta.get('bindingness'),
        'binding_scope': meta.get('binding_scope'),
        'canonical_citation': meta.get('canonical_citation'),
        'canonical_key': meta.get('canonical_key'),
        'issuing_body_id': meta.get('issuing_body_id'),
        'issuing_body': issuing_body,
        'doc_status': meta.get('doc_status'),
        'version_kind': meta.get('version_kind'),
        'authored_at': _to_iso(meta.get('authored_at')),
        'published_at': _to_iso(meta.get('published_at')),
        'effective_from': _to_iso(meta.get('effective_from')),
        'effective_to': _to_iso(meta.get('effective_to')),
        'as_of_date': _to_iso(meta.get('as_of_date')),
        'source_homepage': meta.get('source_homepage'),
    }

    return pack_document_meta({
        'id': item_id,
        'doi': '',
        'title': title,
        'abstract': snippet,
        'introduction': '',
        'authors': [],
        'organizations': organizations,
        'categories': categories,
        'publish_date': _select_publish_date(meta),
        'journal': meta.get('source_slug') or '',
        'license': '',
        'url': f'{base_url}/documents/{item_id}' if item_id else '',
        'url_source': _build_url_source(meta),
        'url_markdown': (
            f'{base_url}/api/markdown/plain/{item_id}' if item_id else ''
        ),
    }, extended)


async def _resolve_policy_doc_id(identifier: str) -> Optional[str]:
    source, id_type, id_value = parse_identifier(identifier)
    if source != POLICY:
        raise ValueError(f'Unsupported identifier source: {source}')
    corpus = policy_config_from_identifier(identifier)

    if id_type != 'doc_id':
        raise ValueError(f'Unsupported policy identifier type: {id_type}')
    sql = build_resolve_policy_doc_id_sql(
        doc_table=corpus.doc_table,
    )
    rows = await execute_query(sql, (str(id_value),), access_mode='read')
    if not rows:
        return None
    return rows[0].get('doc_id')


async def _fetch_policy_document(
    doc_id: str,
    *,
    corpus: PolicyCorpusConfig = POLICY_CA_CONFIG,
    include_text_content: bool = False,
) -> Optional[dict[str, Any]]:
    sql = build_fetch_policy_document_sql(
        doc_table=corpus.doc_table,
        jurisdiction_table=POLICY_JURISDICTION_TABLE,
        issuing_body_table=POLICY_ISSUING_BODY_TABLE,
        chunk_table=corpus.chunk_table,
        chunk_doc_id_column=corpus.chunk_doc_id_column,
        source_table=POLICY_SOURCE_TABLE,
        published_at_sql=_publish_date_as_date_sql('d'),
        include_text_content=include_text_content,
    )
    rows = await execute_query(sql, (doc_id,), access_mode='read')
    return rows[0] if rows else None


async def _fetch_policy_chunks(
    doc_id: str,
    *,
    corpus: PolicyCorpusConfig = POLICY_CA_CONFIG,
    limit: Optional[int] = None,
) -> list[dict[str, Any]]:
    sql = build_fetch_policy_chunks_sql(
        chunk_table=corpus.chunk_table,
        chunk_doc_id_column=corpus.chunk_doc_id_column,
        limit=limit,
    )
    values: list[Any] = [doc_id]
    if limit and limit > 0:
        values.append(limit)
    return await execute_query(sql, tuple(values), access_mode='read')


def build_policy_markdown(document: dict[str, Any]) -> str:
    doc_id = document.get('doc_id') or ''
    item_id = policy_public_id(doc_id, document.get('jurisdiction_code'))
    title = (
        document.get('doc_title')
        or document.get('canonical_citation')
        or document.get('canonical_key')
        or doc_id
    )
    lines = [f'# {title}', '']

    lines.extend([
        '## Metadata',
        f'- ID: {item_id}' if doc_id else '',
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


async def get_policy_meta_by_id(identifier: str) -> Optional[dict[str, Any]]:
    source, id_type, id_value = parse_identifier(identifier)
    if source != POLICY:
        return None
    corpus = policy_config_from_identifier(identifier)

    doc_id = str(id_value)
    if not doc_id:
        return None

    raw = await _fetch_policy_document(
        doc_id,
        corpus=corpus,
        include_text_content=False,
    )
    if not raw:
        return None

    raw['id'] = policy_public_id(doc_id, raw.get('jurisdiction_code'))
    raw['top_chunk_id'] = raw.get('chunk_id')
    raw['content'] = raw.get('chunk_content') or ''
    raw['snippet'] = _format_snippet(
        raw.get('content'),
        DEFAULT_SNIPPET_CHARS,
    )
    return pack_policy_meta(raw)


async def get_policy_markdown_content(
    identifier: str,
    return_content: bool = False,
    fast: bool = False,
) -> tuple[Optional[str], Optional[str]]:
    del return_content
    corpus = policy_config_from_identifier(identifier)
    doc_id = await _resolve_policy_doc_id(identifier)
    if not doc_id:
        return None, None

    document = await _fetch_policy_document(
        doc_id,
        corpus=corpus,
        include_text_content=True,
    )
    if not document:
        return None, None

    markdown = build_policy_markdown(document)
    if fast and len(markdown) > 12000:
        markdown = markdown[:12000] + '\n\n...'
    return None, markdown


async def get_policy_knowledge_cutoff_dates() -> dict[str, Optional[str]]:
    async def _get(corpus: PolicyCorpusConfig) -> tuple[str, Optional[str]]:
        sql = build_policy_knowledge_cutoff_sql(
            doc_table=corpus.doc_table,
            published_at_sql=_publish_date_as_date_sql(corpus.doc_table),
        )
        rows = await execute_query(sql, (), access_mode='read')
        cutoff = _to_iso(rows[0].get('cutoff')) if rows else None
        return corpus.public_code.lower().replace('-', '_'), cutoff

    pairs = await asyncio.gather(*(_get(corpus) for corpus in POLICY_CORPORA))
    return {
        f'policy_{code.rsplit("_", 1)[-1]}_cutoff_date': cutoff
        for code, cutoff in pairs
    }


class QueryConfigurationPolicy(BaseModel):
    refine_query: bool = False
    rerank: bool = False
    jurisdictions: Optional[list[PolicyJurisdiction]] = None
    snippet_chars: int = DEFAULT_SNIPPET_CHARS
    refresh: SkipJsonSchema[bool] = False
    model_config = ConfigDict(
        json_schema_extra={
            'example': {
                'refine_query': False,
                'rerank': False,
                'jurisdictions': ['US-CA', 'US-TX', 'US-WA'],
                'snippet_chars': 280,
            }
        }
    )


def _selected_policy_corpora(
    jurisdictions: Optional[list[str]],
) -> tuple[PolicyCorpusConfig, ...]:
    if not jurisdictions:
        return POLICY_CORPORA
    selected: list[PolicyCorpusConfig] = []
    seen: set[str] = set()
    for jurisdiction in jurisdictions:
        code = normalize_policy_jurisdiction(jurisdiction)
        if not code:
            continue
        key = code.lower()
        if key in seen:
            continue
        selected.append(POLICY_CORPORA_BY_CODE[key])
        seen.add(key)
    return tuple(selected) or POLICY_CORPORA


def _as_float(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _normalize_policy_fusion_scores(
    candidates: list[dict[str, Any]],
) -> None:
    scores = [_as_float(row.get('fusion_score')) for row in candidates]
    if not scores:
        return

    min_score = min(scores)
    max_score = max(scores)
    score_range = max_score - min_score
    for row, score in zip(candidates, scores):
        if score_range > 0.0:
            normalized = (score - min_score) / score_range
        elif max_score > 0.0:
            normalized = 1.0
        else:
            normalized = 0.0
        row['normalized_fusion_score'] = normalized


async def query_policy(
    topic: str | list[str],
    max_results: int = DEFAULT_RESULTS,
    config: QueryConfigurationPolicy | dict | None = None,
    agent_request: bool = False,
    debug: bool = False,
):
    print('QUERY POLICY: Input ============================================')
    if config is None:
        config = QueryConfigurationPolicy()
    elif isinstance(config, dict):
        config = QueryConfigurationPolicy(**config)
    else:
        config = config.model_copy(deep=True)
    print(topic, max_results, config)

    max_results = min(max_results, MAX_RESULTS)
    if agent_request:
        print('🤖  Call from agent request.')

    query_cache_key = {
        'dataset': POLICY,
        'topic': topic,
        'config': config.model_dump(),
    }
    del query_cache_key['config']['refresh']
    if config.refresh:
        print(f'🔍 Skipping query cache: {query_cache_key}')
    else:
        cached_result = await query_cache_async(query_cache_key, pack_policy_meta)
        if cached_result:
            return cached_result

    if isinstance(topic, str) and config.refine_query:
        print('> Refining query...')
        topic_items = await refine_query(topic)
    else:
        topic_items = normalize_topic_items(topic)
    query_text = topic_query_text(topic_items)
    bm25_keywords = topic_items
    print('Parsed query: ', {
        'items': topic_items,
        'query_text': query_text,
    })

    query_vector = None
    try:
        query_vector = await text_encode(query_text, query=True)
    except Exception as exc:
        print(
            '⚠️ policy vector embedding unavailable, '
            f'continuing with lexical retrieval only: {exc}'
        )
        query_vector = None

    rerank_input_limit = get_rerank_input_limit(max_results)
    corpora = _selected_policy_corpora(config.jurisdictions)

    async def _query_corpus(corpus: PolicyCorpusConfig) -> list[dict[str, Any]]:
        sql, values = template_hybrid_search_policy(
            corpus.doc_table,
            query_vector,
            bm25_keywords,
            final_k=rerank_input_limit,
            corpus=corpus,
        )
        if debug:
            print(f'[DEBUG] Hybrid SQL for policy {corpus.public_code}:')
            print(sql)
            print('[DEBUG] Hybrid SQL values:')
            print(values)
        return await execute_query(sql, values, access_mode='read')

    row_groups = await asyncio.gather(*(_query_corpus(c) for c in corpora))
    if not any(row_groups):
        print('> policy retrieval produced no documents')
        return []

    candidate_documents: list[dict[str, Any]] = []
    for row_group in row_groups:
        corpus_candidates: list[dict[str, Any]] = []
        for row in row_group:
            normalized_row = _normalize_temporal_fields(row)
            doc_id = str(normalized_row.get('doc_id') or '').strip()
            if not doc_id:
                continue
            normalized_row['id'] = policy_public_id(
                doc_id,
                normalized_row.get('jurisdiction_code'),
            )
            snippet_source = (
                normalized_row.get('top_chunk_content')
                or normalized_row.get('description')
                or ''
            )
            normalized_row['snippet'] = _format_snippet(
                snippet_source,
                config.snippet_chars,
            )
            corpus_candidates.append(normalized_row)
        _normalize_policy_fusion_scores(corpus_candidates)
        candidate_documents.extend(corpus_candidates)

    if not candidate_documents:
        print('> policy retrieval produced no normalized documents')
        return []

    raw_candidate_count = len(candidate_documents)
    candidate_documents = sorted(
        candidate_documents,
        key=lambda item: (
            item.get('normalized_fusion_score') or 0.0,
            item.get('fusion_score') or 0.0,
        ),
        reverse=True,
    )[:rerank_input_limit]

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
            scores = await rerank(query_text, rerank_documents)
            for idx, score in enumerate(scores):
                candidate_documents[idx]['rank_score'] = score
            rerank_success = True
        except Exception as exc:
            print(f'Error: {exc}')

    if not rerank_success:
        for row in candidate_documents:
            row['rank_score'] = row.get('normalized_fusion_score') or 0.0

    final_results = sorted(
        candidate_documents,
        key=lambda item: item.get('rank_score') or 0.0,
        reverse=True,
    )[:max_results]

    print(
        '> policy retrieval summary: '
        f'raw_candidate_documents={raw_candidate_count}, '
        f'rerank_input_documents={len(candidate_documents)}, '
        f'final_documents={len(final_results)}'
    )

    if final_results:
        await upsert_cache_async(query_cache_key, final_results, debug=debug)
    return pack_resp_for_agent(final_results, pack_policy_meta)


async def query_policy_chunks_in_document(
    document_id: str,
    topic: list[str],
    limit: int = 3,
) -> list[str]:
    # For in-document RAG, each chunk is the retrieval candidate.
    print(
        '> policy chunk search: '
        f'document_id={document_id}, limit={limit}'
    )
    corpus = policy_config_from_identifier(document_id)
    doc_id = await _resolve_policy_doc_id(document_id)
    if not doc_id:
        print('> policy chunk search: document not found')
        raise LookupError('Document not found')
    if limit <= 0:
        return []

    topic_items = normalize_topic_items(topic)
    query_text = topic_query_text(topic_items)
    query_embeddings = None
    try:
        query_embeddings = await text_encode([query_text], query=True)
    except Exception as exc:
        print(
            '⚠️ policy in-document vector lookup unavailable, '
            f'continuing with lexical scoring only: {exc}'
        )
    rerank_input_limit = get_rerank_input_limit(limit)
    rows = await query_hybrid_chunks_in_document(
        table_name=corpus.chunk_table,
        bm25_index_name=corpus.chunk_bm25_index,
        document_filter_sql=(
            f'{{alias}}.{corpus.chunk_doc_id_column} = %s::uuid'
        ),
        candidate_id_column='id',
        order_column='ordinal',
        query_vector=query_embeddings[0] if query_embeddings else None,
        topic_or_keyword=query_text,
        document_id_value=doc_id,
        limit=rerank_input_limit,
        vector_candidate_k=rerank_input_limit,
        bm25_candidate_k=rerank_input_limit,
        vector_conf_full_distance=HYBRID_VECTOR_CONF_FULL_DISTANCE,
        vector_conf_zero_distance=HYBRID_VECTOR_CONF_ZERO_DISTANCE,
        bm25_weight=HYBRID_BM25_WEIGHT,
    )
    print(f'> policy chunk search hybrid hits: {len(rows)}')
    if len(rows) <= 1:
        return rows[:limit]
    try:
        scores = await rerank(
            query_text,
            [row[:1536] for row in rows],
        )
        ranked = sorted(
            zip(rows, scores),
            key=lambda item: item[1],
            reverse=True,
        )
        return [row for row, _ in ranked[:limit]]
    except Exception as exc:
        print(f'⚠️ policy chunk rerank unavailable: {exc}')
        return rows[:limit]


__all__ = [
    'POLICY',
    'POLICY_CORPORA',
    'POLICY_CORPUS_CODES',
    'PolicyCorpusConfig',
    'QueryConfigurationPolicy',
    'build_policy_markdown',
    'get_policy_markdown_content',
    'get_policy_meta_by_id',
    'get_policy_knowledge_cutoff_dates',
    'pack_policy_meta',
    'policy_config_from_identifier',
    'policy_public_id',
    'query_policy',
    'query_policy_chunks_in_document',
]
