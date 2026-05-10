import asyncio
import calendar
import hashlib
import json
import logging
import os
import re
import httpx
import xml.etree.ElementTree as ET

from lib.env import GlobalConfig
from lib.db import SUB_QUERY_COUNT, execute_query, query
from lib.jats import jats_to_markdown
from lib.embedding import text_encode
from lib.llm import refine_query
from lib.reranker import (
    MAX_RERANK_INPUT_LEN,
    get_rerank_input_limit,
    rerank,
)
from lib.document import (
    cached_markdown,
    download_cached_markdown,
    normalize_standard_document_id,
    upload_markdown,
)
from lib.oai import BaseOAIHarvester
from dataclasses import asdict, dataclass, field
from datetime import date
from pydantic import BaseModel, ConfigDict
from pydantic.json_schema import SkipJsonSchema
from psycopg.types.json import Jsonb
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple, Union

from lib.retrieval import (
    DEFAULT_RESULTS,
    MAX_RESULTS, MAX_SUBQUERY_COUNT,
    download_resource, get_public_base_url,
    HYBRID_BM25_WEIGHT,
    HYBRID_SEMANTIC_SCORE_MAX,
    HYBRID_VECTOR_CONF_FULL_DISTANCE,
    HYBRID_VECTOR_CONF_ZERO_DISTANCE,
    hybrid_vector_component,
    hybrid_vector_similarity,
    normalize_doi,
    normalize_topic_items,
    normalize_identifier, pack_max_score, pack_resp_for_agent,
    pack_document_meta,
    parse_identifier,
    query_cache_async,
    SCORING_YEAR_RANGE,
    topic_query_text,
    unaccent, upsert_cache_async,
)
from lib.db import index_name, table_name
from lib.sql import (
    build_pubmed_bm25_candidate_sql,
    build_enriched_pubmed_search_sql,
    build_fetch_pubmed_article_info_sql,
    build_hybrid_search_pubmed_sql,
    build_pubmed_filter_sql,
    build_pubmed_vector_candidate_sql,
    build_upsert_pubmed_article_sql,
    build_upsert_pubmed_citations_sql,
    build_upsert_pubmed_journal_sql,
    hybrid_bm25_component_sql,
    hybrid_vector_component_sql,
)
from lib.markdown_queue import request_markdown_priority_for_documents_soon
from lib.upstream import (
    UpstreamBusyError,
    UpstreamGateSpec,
    run_upstream_operation,
)
# table names
PUBMED_ARTICLE_TABLE = table_name('data_pubmed')
PUBMED_CITATION_TABLE = table_name('data_pubmed_citation')
PUBMED_JOURNALS_TABLE = table_name('data_pubmed_journals')
PUBMED_VECTOR_COLUMN = "vector"
PUBMED_TITLE_ABSTRACT_BM25_INDEX = index_name(
    'data_pubmed__title_abstract__field_aware_bm25_idx'
)
PUBMED_HYBRID_BM25_FIELDS = ['title', 'abstract']
PUBMED_HYBRID_BM25_FIELD_WEIGHTS = [2.0, 1.0]
PUBMED_HYBRID_VECTOR_CANDIDATE_K = 300
PUBMED_HYBRID_BM25_CANDIDATE_K = 300
# PubMed gets a weaker recency prior than arXiv because older landmark
# papers still remain highly relevant in medical search.
PUBMED_SEMANTIC_WEIGHT = 0.95
PUBMED_RECENCY_WEIGHT = 0.05
PUBMED_RECENCY_WINDOW_DAYS = max(30, 365 * SCORING_YEAR_RANGE)
PUBMED_HYBRID_VECTOR_COMPONENT_SQL = hybrid_vector_component_sql(
    'scored.vector_distance',
    'scored.vector_sim',
    full_distance=HYBRID_VECTOR_CONF_FULL_DISTANCE,
    zero_distance=HYBRID_VECTOR_CONF_ZERO_DISTANCE,
)
PUBMED_HYBRID_BM25_COMPONENT_SQL = hybrid_bm25_component_sql(
    'scored.bm25_norm',
    weight=HYBRID_BM25_WEIGHT,
)
PUBMED_VECTOR_ONLY_SIM_SQL = (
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
PUBMED_VECTOR_ONLY_COMPONENT_SQL = hybrid_vector_component_sql(
    'docs.vector_distance',
    PUBMED_VECTOR_ONLY_SIM_SQL,
    full_distance=HYBRID_VECTOR_CONF_FULL_DISTANCE,
    zero_distance=HYBRID_VECTOR_CONF_ZERO_DISTANCE,
)
IGNORED_CATEGORY_FILTERS = {
    'biomedical literature',
    'life science literature',
    'life-science literature',
    'medline',
    'pmc',
    'pubmed',
    'pubmed central',
}

# data features
PUBMED = 'pubmed'
MAX_REFERENCE_COUNT = 200
MAX_INTEGER = 2147483647
MIN_PUBLISH_DATE = 17000100
MAX_PUBLISH_DATE = 21001231
DEFAULT_DATE_RANGE_START = 0
DEFAULT_DATE_RANGE_END = 0
MIN_DATE_RANGE = 0
MAX_DATE_RANGE = 99991231

def _to_optional_int(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    normalized = str(value).strip()
    return int(normalized) if normalized.isdigit() else None


def _normalize_numeric_ids(ids: list, id_type: str) -> list[int]:
    return [
        int(normalize_identifier(PUBMED, id_type, i))
        for i in ids
    ]


def publish_date_year_sql(expr: str) -> str:
    return f"(({expr}) / 10000)::integer"


def publish_date_month_sql(expr: str) -> str:
    return f"((({expr}) / 100) %% 100)::integer"


def publish_date_day_sql(expr: str) -> str:
    return f"(({expr}) %% 100)::integer"


def publish_date_start_sql(expr: str) -> str:
    year = publish_date_year_sql(expr)
    month = publish_date_month_sql(expr)
    day = publish_date_day_sql(expr)
    return (
        "CASE "
        f"WHEN {month} = 0 THEN make_date({year}, 1, 1) "
        f"WHEN {day} = 0 THEN make_date({year}, {month}, 1) "
        f"ELSE make_date({year}, {month}, {day}) "
        "END"
    )


def publish_date_end_sql(expr: str) -> str:
    year = publish_date_year_sql(expr)
    month = publish_date_month_sql(expr)
    day = publish_date_day_sql(expr)
    return (
        "CASE "
        f"WHEN {month} = 0 THEN make_date({year}, 12, 31) "
        f"WHEN {day} = 0 THEN "
        f"(make_date({year}, {month}, 1) + "
        "INTERVAL '1 month - 1 day')::date "
        f"ELSE make_date({year}, {month}, {day}) "
        "END"
    )


def template_filter(
    categories: Optional[list[str]] = None,
    journal: Optional[list[str]] = None,
    date_range_start: int = DEFAULT_DATE_RANGE_START,
    date_range_end: int = DEFAULT_DATE_RANGE_END,
    date_range_start_precision: Optional[str] = None,
    date_range_end_precision: Optional[str] = None,
    article_alias: str = "base",
) -> tuple[str, list]:
    return build_pubmed_filter_sql(
        categories=normalize_categories(categories),
        journals=assert_journal(journal),
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        date_range_start_precision=date_range_start_precision,
        date_range_end_precision=date_range_end_precision,
        publish_date_start_sql=publish_date_start_sql,
        publish_date_end_sql=publish_date_end_sql,
        publish_date_day_sql=publish_date_day_sql,
        article_alias=article_alias,
    )


def template_fetch_pubmed_article_info(
    ids: list,
    id_type: Literal["id", "pmid", "pmcid", "doi"] = "id",
) -> tuple:
    if id_type in {'id', 'pmid', 'pmcid'}:
        normalized_ids = _normalize_numeric_ids(ids, id_type)
    else:
        normalized_ids = [normalize_identifier(PUBMED, id_type, i) for i in ids]
    return build_fetch_pubmed_article_info_sql(
        table_name=PUBMED_ARTICLE_TABLE,
        ids=ids,
        id_type=id_type,
        normalized_ids=normalized_ids,
        publish_date_year_sql=publish_date_year_sql,
        publish_date_month_sql=publish_date_month_sql,
        publish_date_day_sql=publish_date_day_sql,
        publish_date_start_sql=publish_date_start_sql,
        publish_date_end_sql=publish_date_end_sql,
    )

def _build_pubmed_recency_date_sql(publish_date_expr: str) -> str:
    year = publish_date_year_sql(publish_date_expr)
    month = publish_date_month_sql(publish_date_expr)
    day = publish_date_day_sql(publish_date_expr)
    # PubMed dates are often year-only or year-month. Use a midpoint-like
    # representative date so coarse metadata does not get over-rewarded
    # as if it landed on the latest possible day in the period.
    return f"""CASE
        WHEN {publish_date_expr} IS NULL OR {publish_date_expr} <= 0
            THEN NULL::date
        WHEN {month} = 0
            THEN make_date({year}, 7, 1)
        WHEN {day} = 0
            THEN make_date({year}, {month}, 15)
        ELSE make_date({year}, {month}, {day})
    END"""

def template_hybrid_search_pubmed(
    table_name: str,
    vector: Optional[str],
    keywords: Sequence[str],
    categories: Optional[list[str]] = None,
    journal: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = DEFAULT_DATE_RANGE_END,
    date_range_start_precision: Optional[str] = None,
    date_range_end_precision: Optional[str] = None,
    final_k: int = SUB_QUERY_COUNT,
) -> tuple:
    hybrid_sql, hybrid_values = build_hybrid_search_pubmed_sql(
        table_name=table_name,
        vector_column=PUBMED_VECTOR_COLUMN,
        bm25_index_name=PUBMED_TITLE_ABSTRACT_BM25_INDEX,
        bm25_fields=PUBMED_HYBRID_BM25_FIELDS,
        bm25_field_weights=PUBMED_HYBRID_BM25_FIELD_WEIGHTS,
        vector_candidate_k=PUBMED_HYBRID_VECTOR_CANDIDATE_K,
        bm25_candidate_k=PUBMED_HYBRID_BM25_CANDIDATE_K,
        hybrid_vector_component_sql=PUBMED_HYBRID_VECTOR_COMPONENT_SQL,
        hybrid_bm25_component_sql=PUBMED_HYBRID_BM25_COMPONENT_SQL,
        vector_only_sim_sql=PUBMED_VECTOR_ONLY_SIM_SQL,
        vector_only_component_sql=PUBMED_VECTOR_ONLY_COMPONENT_SQL,
        semantic_score_max=HYBRID_SEMANTIC_SCORE_MAX,
        semantic_weight=PUBMED_SEMANTIC_WEIGHT,
        recency_weight=PUBMED_RECENCY_WEIGHT,
        recency_window_days=PUBMED_RECENCY_WINDOW_DAYS,
        publish_date_year_sql=publish_date_year_sql,
        publish_date_month_sql=publish_date_month_sql,
        publish_date_day_sql=publish_date_day_sql,
        publish_date_start_sql=publish_date_start_sql,
        publish_date_end_sql=publish_date_end_sql,
        vector=vector,
        keywords=keywords,
        categories=normalize_categories(categories),
        journals=assert_journal(journal),
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        date_range_start_precision=date_range_start_precision,
        date_range_end_precision=date_range_end_precision,
        final_k=final_k,
    )
    return build_enriched_pubmed_search_sql(
        hybrid_sql=hybrid_sql,
        hybrid_values=hybrid_values,
        table_name=table_name,
        publish_date_year_sql=publish_date_year_sql,
        publish_date_month_sql=publish_date_month_sql,
        publish_date_day_sql=publish_date_day_sql,
        publish_date_start_sql=publish_date_start_sql,
        publish_date_end_sql=publish_date_end_sql,
    )


def _pubmed_recency_score(publish_date: Optional[int]) -> float:
    if not publish_date or publish_date <= 0:
        return 0.0
    year = publish_date // 10000
    month = (publish_date // 100) % 100
    day = publish_date % 100
    if month == 0:
        published_on = date(year, 7, 1)
    elif day == 0:
        published_on = date(year, month, 15)
    else:
        published_on = date(year, month, day)
    elapsed_days = min(
        max((date.today() - published_on).days, 0),
        PUBMED_RECENCY_WINDOW_DAYS,
    )
    return max(0.0, 1.0 - elapsed_days / PUBMED_RECENCY_WINDOW_DAYS)


def _pubmed_fusion_score(
    *,
    vector_distance: Optional[float],
    bm25_norm: float,
    publish_date: Optional[int],
) -> float:
    semantic_score = (
        hybrid_vector_component(vector_distance)
        + HYBRID_BM25_WEIGHT * bm25_norm
    ) / HYBRID_SEMANTIC_SCORE_MAX
    return (
        PUBMED_SEMANTIC_WEIGHT * semantic_score
        + PUBMED_RECENCY_WEIGHT * _pubmed_recency_score(publish_date)
    )


def _merge_pubmed_hybrid_candidates(
    vector_rows: list[dict],
    bm25_rows: list[dict],
    *,
    final_k: int,
) -> list[dict]:
    merged: dict[int, dict] = {}
    for row in vector_rows:
        doc_id = row.get('id')
        if doc_id is None:
            continue
        merged.setdefault(doc_id, {
            'id': doc_id,
            'publish_date': row.get('publish_date'),
        })['vector_distance'] = row.get('vector_distance')
    for row in bm25_rows:
        doc_id = row.get('id')
        if doc_id is None:
            continue
        entry = merged.setdefault(doc_id, {
            'id': doc_id,
            'publish_date': row.get('publish_date'),
        })
        entry['bm25_score'] = row.get('bm25_score') or 0.0
        if entry.get('publish_date') is None:
            entry['publish_date'] = row.get('publish_date')

    max_bm25 = max(
        (row.get('bm25_score') or 0.0 for row in merged.values()),
        default=0.0,
    )
    for row in merged.values():
        vector_distance = row.get('vector_distance')
        bm25_score = row.get('bm25_score') or 0.0
        bm25_norm = bm25_score / max_bm25 if max_bm25 > 0.0 else 0.0
        row['bm25_score'] = bm25_score
        row['vector_sim'] = hybrid_vector_similarity(vector_distance)
        row['bm25_norm'] = bm25_norm
        row['fusion_score'] = _pubmed_fusion_score(
            vector_distance=vector_distance,
            bm25_norm=bm25_norm,
            publish_date=row.get('publish_date'),
        )
    limit = max(int(final_k or 0), 1)
    return sorted(
        merged.values(),
        key=lambda item: (-item['fusion_score'], item['id']),
    )[:limit]


async def _fetch_pubmed_search_rows_for_candidates(
    candidates: list[dict],
) -> list[dict]:
    if not candidates:
        return []
    candidate_by_id = {row['id']: row for row in candidates}
    sql, values = template_fetch_pubmed_article_info(
        [row['id'] for row in candidates],
        id_type='pmcid',
    )
    meta_rows = await execute_query(sql, values, access_mode='read')
    meta_by_id = {row['id']: row for row in meta_rows}
    enriched_rows: list[dict] = []
    for candidate in candidates:
        meta = meta_by_id.get(candidate['id'])
        if not meta:
            continue
        candidate_scores = candidate_by_id[candidate['id']]
        meta['vector_distance'] = candidate_scores.get('vector_distance')
        meta['bm25_score'] = candidate_scores.get('bm25_score') or 0.0
        meta['vector_sim'] = candidate_scores.get('vector_sim') or 0.0
        meta['bm25_norm'] = candidate_scores.get('bm25_norm') or 0.0
        meta['fusion_score'] = candidate_scores.get('fusion_score') or 0.0
        enriched_rows.append(meta)
    return enriched_rows


async def _query_pubmed_parallel_hybrid(
    *,
    query_vector: str,
    keywords: Sequence[str],
    categories: list[str],
    journal: list[str],
    date_range_start: int,
    date_range_end: int,
    date_range_start_precision: Optional[str],
    date_range_end_precision: Optional[str],
    final_k: int,
    bm25_task: Optional[asyncio.Task] = None,
) -> list[dict]:
    vector_sql, vector_values = build_pubmed_vector_candidate_sql(
        table_name=PUBMED_ARTICLE_TABLE,
        vector_column=PUBMED_VECTOR_COLUMN,
        vector_candidate_k=PUBMED_HYBRID_VECTOR_CANDIDATE_K,
        publish_date_start_sql=publish_date_start_sql,
        publish_date_end_sql=publish_date_end_sql,
        publish_date_day_sql=publish_date_day_sql,
        vector=query_vector,
        categories=categories,
        journals=journal,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        date_range_start_precision=date_range_start_precision,
        date_range_end_precision=date_range_end_precision,
    )
    vector_task = asyncio.create_task(
        execute_query(vector_sql, vector_values, access_mode='read')
    )
    if bm25_task is None:
        bm25_sql, bm25_values = build_pubmed_bm25_candidate_sql(
            table_name=PUBMED_ARTICLE_TABLE,
            bm25_index_name=PUBMED_TITLE_ABSTRACT_BM25_INDEX,
            bm25_fields=PUBMED_HYBRID_BM25_FIELDS,
            bm25_field_weights=PUBMED_HYBRID_BM25_FIELD_WEIGHTS,
            bm25_candidate_k=PUBMED_HYBRID_BM25_CANDIDATE_K,
            publish_date_start_sql=publish_date_start_sql,
            publish_date_end_sql=publish_date_end_sql,
            publish_date_day_sql=publish_date_day_sql,
            keywords=keywords,
            categories=categories,
            journals=journal,
            date_range_start=date_range_start,
            date_range_end=date_range_end,
            date_range_start_precision=date_range_start_precision,
            date_range_end_precision=date_range_end_precision,
        )
        bm25_task = asyncio.create_task(
            execute_query(bm25_sql, bm25_values, access_mode='read')
        )
    vector_rows, bm25_rows = await asyncio.gather(vector_task, bm25_task)
    candidates = _merge_pubmed_hybrid_candidates(
        vector_rows,
        bm25_rows,
        final_k=final_k,
    )
    return await _fetch_pubmed_search_rows_for_candidates(candidates)


def assert_journal(journal: Optional[list[str]] = None) -> list[str]:
    if not journal:
        return []
    seen: dict[str, bool] = {}
    for value in journal:
        if not isinstance(value, str):
            raise ValueError(f"Journal must be a list[str]: {value}")
        normalized = unaccent(value).lower().strip()
        if normalized:
            seen[normalized] = True
    return list(seen.keys())


def normalize_categories(categories: Optional[list[str]] = None) -> list[str]:
    if categories is None:
        return []
    normalized: list[str] = []
    seen: set[str] = set()
    for value in categories:
        if not isinstance(value, str):
            raise ValueError(f"Category entries must be strings: {value}")
        trimmed = value.strip()
        if trimmed.lower() in IGNORED_CATEGORY_FILTERS:
            continue
        if trimmed and trimmed not in seen:
            seen.add(trimmed)
            normalized.append(trimmed)
    return normalized


async def get_pubmed_knowledge_cutoff_date() -> Optional[str]:
    """Return the latest publication date available in PubMed data as an ISO string."""
    sql = f"""SELECT
        MAX({publish_date_end_sql('publish_date')}) AS cutoff_last_day
        FROM {PUBMED_ARTICLE_TABLE}
        WHERE {publish_date_end_sql('publish_date')} <= CURRENT_DATE"""
    result = await execute_query(sql, ())
    if not result:
        return None
    row = result[0]
    cutoff_last_day = row.get('cutoff_last_day')
    if cutoff_last_day:
        try:
            candidate = cutoff_last_day if isinstance(
                cutoff_last_day, date) else date.fromisoformat(str(cutoff_last_day))
        except Exception:
            candidate = None
        if candidate:
            return candidate.isoformat()
    return None
def _format_pubmed_publish_date(meta: dict) -> str:
    publish_date = meta.get('publish_date')
    if publish_date:
        digits = f"{int(publish_date):08d}"
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    first_day = meta.get('pub_date_first_day')
    if first_day:
        return first_day
    pub_date_year_month = meta.get('pub_date_year_month')
    if pub_date_year_month:
        digits = f"{int(pub_date_year_month):06d}"
        return f"{digits[:4]}-{digits[4:6]}-00"
    pub_date_year = meta.get('pub_date_year')
    if pub_date_year:
        return f"{int(pub_date_year):04d}-00-00"
    return None


def _format_external_pmid(value: object) -> str:
    if value is None:
        return ''
    return ''.join(re.findall(r'\d+', str(value).strip()))


def _format_external_pmcid(value: object) -> str:
    if value is None:
        return ''
    raw = str(value).strip()
    if raw.upper().startswith('PMC'):
        raw = raw[3:]
    raw = raw.split('.', 1)[0]
    digits = ''.join(re.findall(r'\d+', raw))
    return f'PMC{digits}' if digits else ''


def pack_pubmed_meta(meta: dict) -> dict:
    pmcid = _format_external_pmcid(meta.get('pmcid') or meta.get('id'))
    pmid = _format_external_pmid(meta.get('pmid'))
    id = f'PMCID:{pmcid}' if pmcid else ''
    if not id and pmid:
        id = f'PMID:{pmid}'
    url_source = meta.get('url') or ''
    base_url = get_public_base_url()
    url = f"{base_url}/documents/{id}" if id else ''
    url_markdown = f"{base_url}/api/markdown/plain/{id}" if id else ''
    return pack_document_meta({
        'id': id,
        'doi': normalize_doi(meta.get('doi')),
        'title': meta.get('title') or '',
        'abstract': meta.get('abstract') or '',
        'introduction': meta.get('introduction') or '',
        'authors': meta.get('authors') or [],
        'organizations': [],
        'categories': meta.get('categories') or [],
        'publish_date': _format_pubmed_publish_date(meta),
        'journal': meta.get('journal') or '',
        'license': '',
        'url': url,
        'url_source': url_source,
        'url_markdown': url_markdown,
        'citation_count': meta.get('citation_count') or 0,
    }, {
        'pmid': pmid,
        'reference_count': meta.get('reference_count') or 0,
        'citation_score': meta.get('citation_score') or 0,
        'impact_score': meta.get('impact_score') or 0,
        'impact_meta': meta.get('impact_meta') or {},
    })


async def get_pubmed_source_meta_by_id(identifier: str) -> Optional[dict]:
    """
    Fetch PubMed article metadata using NCBI E-utilities (efetch).
    Supports identifiers like PMCID:PMC123 and PMID:123.
    """
    try:
        source, id_type, id_value = parse_identifier(identifier)
        if source != 'pubmed':
            print(f"Invalid source for PubMed fetch: {source}")
            return None
    except ValueError as e:
        print(f"Identifier parsing error: {e}")
        return None

    # Resolve to PMID if necessary
    pmid = await resolve_to_pmid(id_type, str(id_value))

    if not pmid:
        print(f"Could not resolve identifier to PMID: {identifier}")
        return None

    url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed&id={pmid}&retmode=xml"
    print(f"Fetching PubMed meta from API: {url}")
    xml_data = await download_resource(
        url,
        rate_limit_key=NCBI_EUTILS_RATE_LIMIT_KEY,
        rate_limit_seconds=NCBI_EUTILS_MIN_INTERVAL_SECONDS,
    )
    if not xml_data:
        return None

    try:
        if isinstance(xml_data, bytes):
            xml_data = xml_data.decode('utf-8')

        root = ET.fromstring(xml_data)
        article = root.find('.//PubmedArticle')
        if article is None:
            print(f"No PubmedArticle found for pmid: {pmid}")
            return None

        citation = article.find('.//MedlineCitation')
        article_data = citation.find('.//Article')

        title = article_data.findtext(
            'ArticleTitle', default="").replace('\n', ' ')

        abstract_text = ""
        abstract = article_data.find('Abstract')
        if abstract is not None:
            texts = abstract.findall('AbstractText')
            abstract_text = "\n".join([t.text for t in texts if t.text])

        authors = []
        author_list = article_data.find('AuthorList')
        if author_list is not None:
            for author in author_list.findall('Author'):
                last = author.findtext('LastName', "")
                fore = author.findtext('ForeName', "")
                if last or fore:
                    authors.append(f"{fore} {last}".strip())

        journal = article_data.findtext('Journal/Title', default="")

        doi = ""
        pmcid = ""

        pubmed_data = article.find('.//PubmedData')
        if pubmed_data is not None:
            id_list = pubmed_data.find('ArticleIdList')
            if id_list is not None:
                for aid in id_list.findall('ArticleId'):
                    aid_type = aid.attrib.get('IdType')
                    if aid_type == 'doi':
                        doi = normalize_doi(aid.text)
                    elif aid_type == 'pmc':
                        pmcid = aid.text

        # Date parsing could be complex, simplifying for now
        pub_date_year = 0
        pub_date_year_month = 0

        pub_date = article_data.find('.//PubDate')
        if pub_date is not None:
            year = pub_date.findtext('Year')
            if year and year.isdigit():
                pub_date_year = int(year)
                month = pub_date.findtext('Month')
                # Month can be 'Jan', 'Feb', etc or digits
                month_num = 0
                if month:
                    if month.isdigit():
                        month_num = int(month)
                    else:
                        # Simple mapping, or ignore for now as it's just meta
                        pass
                if month_num:
                    pub_date_year_month = pub_date_year * 100 + month_num

        meta = {
            'pmid': pmid,
            'pmcid': pmcid,
            'doi': doi,
            'title': title,
            'abstract': abstract_text,
            'introduction': '',
            'authors': authors,
            'categories': [],  # Mesh terms could be here but keeping simple
            'publish_date': (
                pub_date_year_month * 100
                if pub_date_year_month
                else pub_date_year * 10000
            ),
            'pub_date_year': pub_date_year,
            'pub_date_year_month': pub_date_year_month,
            'journal': journal,
            'reference_count': 0,
            'citation_count': 0,
            'citation_score': 0,
            'impact_score': 0,
            'impact_meta': {},
            'url': f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            'license': '',
        }

        packed_meta = pack_pubmed_meta(meta)

        # Override fields
        unified_id = packed_meta.get('id') or ''
        if unified_id:
            base_url = get_public_base_url()
            packed_meta['url'] = f"{base_url}/documents/{unified_id}"
            packed_meta['url_markdown'] = (
                f"{base_url}/api/markdown/plain/{unified_id}"
            )

        print(f'✈️ OTF PubMed Meta fetched: {unified_id or identifier}')
        return packed_meta
    except Exception as e:
        print(f"Error parsing PubMed API response: {e}")
        import traceback
        traceback.print_exc()
        return None


async def get_pubmed_article_info_by_id(
    ids: Union[list[str], list[int], tuple[str], tuple[int], str, int],
    raw: bool = False
):
    multiple = isinstance(ids, (list, tuple))
    if not multiple:
        ids = [ids]
    if len(ids) == 0:
        return []
    if isinstance(ids[0], int):
        id_type = "id"
        ids = [str(id) for id in ids]
    else:
        source, id_type, _ = parse_identifier(ids[0])
        if source == 'doi':
            id_type = 'doi'
        ids = [parse_identifier(id)[2] for id in ids]
    sql, values = template_fetch_pubmed_article_info(ids, id_type)
    res = await execute_query(sql, values)
    _prepare_pubmed_raw_rows(res)
    if not raw:
        res = [pack_pubmed_meta(r) for r in res]
    res = res if multiple else (res[0] if res else None)
    if res == None and not multiple and id_type in ("pmcid", "pmid"):
        prefix = 'PMCID:PMC' if id_type == 'pmcid' else 'PMID:'
        res = await get_pubmed_source_meta_by_id(f"{prefix}{ids[0]}")
    if (
        res is not None
        and not multiple
        and not raw
        and id_type in ('pmid', 'pmcid')
    ):
        res = await _ensure_standard_pubmed_meta_id(
            res,
            requested_id_type=id_type,
            requested_id_value=str(ids[0]),
        )
    return res


def _prepare_pubmed_raw_rows(rows: list[dict]) -> None:
    for r in rows:
        r["categories"] = r.get("categories") or []
        authors = r.get("authors") or []
        if isinstance(authors, (list, tuple, set)):
            r["authors"] = [str(author) for author in authors if author]
        elif authors:
            r["authors"] = [str(authors)]
        else:
            r["authors"] = []
        pmid = r.get("pmid")
        pmcid = r.get("pmcid")
        if pmid:
            r["url"] = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
        elif pmcid:
            r["url"] = f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}/"
        else:
            r["url"] = (
                f"https://www.ncbi.nlm.nih.gov/pmc/articles/?term={r['id']}"
            )
        r["categories"] = list(dict.fromkeys(r["categories"]))
        for field in ("pub_date_first_day", "pub_date_last_day"):
            value = r.get(field)
            if isinstance(value, date):
                r[field] = value.isoformat()


async def _standard_pubmed_markdown_id(
    identifier: str,
    meta: dict,
) -> tuple[str, Optional[str]]:
    _, id_type, id_value = parse_identifier(identifier)
    extended = meta.get('extended') or {}

    pmcid = str(extended.get('pmcid') or meta.get('pmcid') or '').strip()
    if not pmcid and id_type == 'pmcid':
        pmcid = str(id_value)
    if not pmcid and id_type == 'pmid':
        pmcid = await resolve_pmid_to_pmcid(str(id_value))

    if pmcid:
        if not pmcid.upper().startswith('PMC'):
            pmcid = f'PMC{pmcid}'
        return normalize_standard_document_id('pubmed', pmcid), pmcid

    pmid = str(extended.get('pmid') or meta.get('pmid') or '').strip()
    if not pmid and id_type == 'pmid':
        pmid = str(id_value)
    if pmid:
        if not pmid.upper().startswith('PM'):
            pmid = f'PM{pmid}'
        return normalize_standard_document_id('pubmed', pmid), None

    raise ValueError(f'Unable to normalize PubMed markdown id: {identifier}')


def _pubmed_standard_markdown_id_from_pmcid(pmcid: str) -> str:
    normalized = str(pmcid).strip()
    if not normalized.upper().startswith('PMC'):
        normalized = f'PMC{normalized}'
    return normalize_standard_document_id('pubmed', normalized)


async def _ensure_standard_pubmed_meta_id(
    meta: dict,
    *,
    requested_id_type: str,
    requested_id_value: str,
) -> dict:
    current_id = str(meta.get('id') or '').strip()
    if current_id.startswith('PMCID:PMC'):
        return meta
    if requested_id_type == 'pmcid':
        normalized_pmcid = str(requested_id_value).strip()
        if not normalized_pmcid.upper().startswith('PMC'):
            normalized_pmcid = f'PMC{normalized_pmcid}'
        public_id = f'PMCID:{normalized_pmcid}'
        updated = dict(meta)
        extended = dict(updated.get('extended') or {})
        updated['extended'] = extended
        updated['id'] = public_id
        base_url = get_public_base_url()
        updated['url'] = f'{base_url}/documents/{public_id}'
        updated['url_markdown'] = (
            f'{base_url}/api/markdown/plain/{public_id}'
        )
        return updated
    if requested_id_type != 'pmid':
        return meta

    pmcid = await resolve_pmid_to_pmcid(str(requested_id_value))
    if not pmcid:
        return meta

    if not pmcid.upper().startswith('PMC'):
        pmcid = f'PMC{pmcid}'
    public_id = f'PMCID:{pmcid}'
    updated = dict(meta)
    extended = dict(updated.get('extended') or {})
    updated['extended'] = extended
    updated['id'] = public_id
    base_url = get_public_base_url()
    updated['url'] = f'{base_url}/documents/{public_id}'
    updated['url_markdown'] = (
        f'{base_url}/api/markdown/plain/{public_id}'
    )
    return updated


def _render_pubmed_markdown(xml_content: str) -> Optional[str]:
    markdown = jats_to_markdown(xml_content)
    if not markdown:
        return None
    markdown = markdown.strip()
    return markdown or None


async def _cache_pubmed_markdown_xml(
    standard_id: str,
    xml_content: str,
) -> tuple[str, str]:
    markdown = _render_pubmed_markdown(xml_content)
    if not markdown:
        raise ValueError('PubMed JATS markdown conversion produced no content.')
    cached = await upload_markdown(standard_id, markdown)
    return cached.url, markdown


async def get_pubmed_markdown_content(
    identifier: str, return_content: bool = False, fast: bool = False
) -> tuple[Optional[str], Optional[str]]:
    meta = await get_pubmed_article_info_by_id(identifier)
    if fast:
        return None, '\n\n'.join([
            f"{meta.get('title', 'No Title')}",
            f"Abstract\n{meta.get('abstract', 'No abstract available.').replace('\n', ' ')}",
            f"Introduction\n{meta.get('introduction', 'No introduction available.').replace('\n', ' ')}",
        ])
    if not meta:
        return None, None

    standard_id, pmcid = await _standard_pubmed_markdown_id(identifier, meta)

    # Check document cache before contacting upstream XML providers.
    try:
        cached = await cached_markdown(standard_id)
        if cached:
            print(f'PubMed MD => Found in document cache: {cached.url}')
            if return_content:
                markdown = await download_cached_markdown(standard_id)
                if markdown:
                    return None, markdown
            return cached.url, None
    except Exception as e:
        print(f'⚠️ Error checking document cache: {e}')

    if pmcid:
        print(f"PubMed MD => Found PMCID: {pmcid}")
        print(f"PubMed MD => Fetching XML for {pmcid}...")
        xml_content = await fetch_pmc_xml(pmcid)
        if xml_content:
            try:
                cached_url, markdown = await _cache_pubmed_markdown_xml(
                    standard_id,
                    xml_content,
                )
                if markdown:
                    print(f"PubMed MD => Successfully converted XML to Markdown")
                    if return_content:
                        return None, markdown
                    return cached_url, None
            except Exception as e:
                print(f"PubMed MD => Error converting XML: {e}")

    return None, None


class QueryConfigurationPubMed(BaseModel):
    refine_query: bool = False
    rerank: bool = False
    categories: Optional[list[str]] = None
    journal: Optional[list[str]] = None
    date_range_start: int = DEFAULT_DATE_RANGE_START
    date_range_end: int = DEFAULT_DATE_RANGE_END
    refresh: SkipJsonSchema[bool] = False
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "refine_query": False,
                "rerank": False,
                "categories": ["Diabetes", "Metabolism"],
                "journal": ["The Lancet"],
                "date_range_start": 20190101,
                "date_range_end": 20241231,
            }
        }
    )
def normalize_date_range(date_range, *, is_start: bool) -> int:
    """
    Coerce a user-supplied date filter into a YYYYMMDD integer.

    Accepts YYYY, YYYYMM, or YYYYMMDD strings/ints. Missing or placeholder
    month/day values (e.g. "00") collapse to the earliest day for range starts
    and the latest day for range ends so the resulting value can be treated as
    a concrete date.
    """
    if date_range in (None, "", 0):
        return 0
    digits = re.sub(r"\D", "", str(date_range).strip())
    if len(digits) < 4:
        raise ValueError(f"Invalid date range value: {date_range}")
    if len(digits) > 8:
        digits = digits[:8]
    year = int(digits[:4])
    if year < 1 or year > 9999:
        raise ValueError(f"Year out of range in date filter: {date_range}")
    month_fragment = digits[4:6] if len(digits) >= 6 else ""
    day_fragment = digits[6:8] if len(digits) == 8 else ""

    if not month_fragment:
        month_val = 1 if is_start else 12
    else:
        raw_month = int(month_fragment)
        if raw_month == 0:
            month_val = 1 if is_start else 12
        else:
            month_val = raw_month
    if month_val < 1 or month_val > 12:
        raise ValueError(f"Month out of range in date filter: {date_range}")

    last_day = calendar.monthrange(year, month_val)[1]
    if not day_fragment:
        day_val = 1 if is_start else last_day
    else:
        raw_day = int(day_fragment)
        if raw_day == 0:
            day_val = 1 if is_start else last_day
        else:
            day_val = min(raw_day, last_day)
    if day_val < 1 or day_val > last_day:
        raise ValueError(f"Day out of range in date filter: {date_range}")

    return year * 10000 + month_val * 100 + day_val


def range_value_to_date(range_value: int) -> Optional[date]:
    if not range_value:
        return None
    digits = f"{int(range_value):08d}"
    year = int(digits[:4])
    month = int(digits[4:6])
    day = int(digits[6:8])
    return date(year, month, day)


def get_date_range_precision(range_value: int | str, *, is_start: bool) -> Optional[str]:
    if not range_value:
        return None
    digits = re.sub(r"\D", "", str(range_value).strip())
    if len(digits) >= 8:
        day_fragment = digits[6:8]
        if day_fragment and day_fragment != "00":
            return "day"
    if len(digits) >= 6:
        month_fragment = digits[4:6]
        if month_fragment and month_fragment != "00":
            return "month"
    if len(digits) >= 4:
        return "year"
    return None


async def query_pubmed(
    topic: str | list[str],
    max_results=DEFAULT_RESULTS,
    config=None,
    agent_request=False,
    debug: bool = False,
):
    print("QUERY PUBMED: Input ================================================")
    if config is None:
        config = QueryConfigurationPubMed()
    elif isinstance(config, dict):
        config = QueryConfigurationPubMed(**config)
    else:
        config = config.model_copy(deep=True)
    print(topic, max_results, config)
    max_results = min(max_results, MAX_RESULTS)
    config.categories = normalize_categories(config.categories)
    if agent_request:
        print("🤖  Call from agent request.")
    raw_date_range_start = config.date_range_start
    raw_date_range_end = config.date_range_end
    if config.date_range_start:
        config.date_range_start = normalize_date_range(
            config.date_range_start, is_start=True)
    if config.date_range_end:
        config.date_range_end = normalize_date_range(
            config.date_range_end, is_start=False)
    start_precision = get_date_range_precision(
        raw_date_range_start, is_start=True) if raw_date_range_start else None
    end_precision = get_date_range_precision(
        raw_date_range_end, is_start=False) if raw_date_range_end else None
    query_cache_key = {
        "dataset": "pubmed",
        "topic": topic,
        "config": config.model_dump(),
    }
    del query_cache_key["config"]["refresh"]
    if config.refresh:
        print(f"🔍 Skipping query cache: {query_cache_key}")
    else:
        cached_result = await query_cache_async(query_cache_key, pack_pubmed_meta)
        if cached_result:
            request_markdown_priority_for_documents_soon(cached_result)
            return cached_result
    if isinstance(topic, str) and config.refine_query:
        print("> Refining query...")
        topic_items = await refine_query(topic)
    else:
        topic_items = normalize_topic_items(topic)
    query_text = topic_query_text(topic_items)
    bm25_keywords = topic_items
    print("Parsed query: ", {
        "items": topic_items,
        "query_text": query_text,
    })
    bm25_task = None
    if bm25_keywords:
        bm25_sql, bm25_values = build_pubmed_bm25_candidate_sql(
            table_name=PUBMED_ARTICLE_TABLE,
            bm25_index_name=PUBMED_TITLE_ABSTRACT_BM25_INDEX,
            bm25_fields=PUBMED_HYBRID_BM25_FIELDS,
            bm25_field_weights=PUBMED_HYBRID_BM25_FIELD_WEIGHTS,
            bm25_candidate_k=PUBMED_HYBRID_BM25_CANDIDATE_K,
            publish_date_start_sql=publish_date_start_sql,
            publish_date_end_sql=publish_date_end_sql,
            publish_date_day_sql=publish_date_day_sql,
            keywords=bm25_keywords,
            categories=config.categories,
            journals=config.journal,
            date_range_start=config.date_range_start,
            date_range_end=config.date_range_end,
            date_range_start_precision=start_precision,
            date_range_end_precision=end_precision,
        )
        bm25_task = asyncio.create_task(
            execute_query(bm25_sql, bm25_values, access_mode='read')
        )
    try:
        query_vector = await text_encode(query_text, query=True)
    except Exception:
        if bm25_task:
            bm25_task.cancel()
        raise
    if debug:
        print("[DEBUG] Parsed query payload:")
        print(json.dumps({
            "items": topic_items,
            "query_text": query_text,
        }, indent=2))
    rerank_input_limit = get_rerank_input_limit(max_results)
    if query_vector and bm25_keywords:
        enriched_results = await _query_pubmed_parallel_hybrid(
            query_vector=query_vector,
            keywords=bm25_keywords,
            categories=config.categories,
            journal=config.journal,
            date_range_start=config.date_range_start,
            date_range_end=config.date_range_end,
            date_range_start_precision=start_precision,
            date_range_end_precision=end_precision,
            final_k=rerank_input_limit,
            bm25_task=bm25_task,
        )
    else:
        if bm25_task:
            bm25_task.cancel()
        sql, values = template_hybrid_search_pubmed(
            PUBMED_ARTICLE_TABLE,
            query_vector,
            bm25_keywords,
            categories=config.categories,
            journal=config.journal,
            date_range_start=config.date_range_start,
            date_range_end=config.date_range_end,
            date_range_start_precision=start_precision,
            date_range_end_precision=end_precision,
            final_k=rerank_input_limit,
        )
        if debug:
            print("[DEBUG] Hybrid SQL:")
            print(sql)
            print("[DEBUG] Hybrid SQL values:")
            print(values)
        enriched_results = await execute_query(sql, values, access_mode='read')
    _prepare_pubmed_raw_rows(enriched_results)

    rerank_success = False
    if config.rerank and len(enriched_results) > 1:
        print("> Reranking...")
        print("> Input size: ", len(enriched_results))
        try:
            documents = [
                "\n".join([
                    f"Title: {row['title']}",
                    f"Abstract: {row['abstract'][:1024]}",
                    f"Introduction: {row['introduction'][:1024]}",
                ])
                for row in enriched_results
            ]
            scores = await rerank(query_text, documents)
            for idx, score in enumerate(scores):
                enriched_results[idx]["rank_score"] = score
            rerank_success = True
        except Exception as exc:
            print(f"Error: {exc}")
    if not rerank_success:
        for row in enriched_results:
            row["rank_score"] = row["fusion_score"]
    final_results = sorted(
        enriched_results, key=lambda x: x["rank_score"], reverse=True)
    final_results = final_results[: max_results]
    if final_results:
        print("Final Results:")
        print(f"{'ID':<8}   {'Vector':<8}   {'BM25':<8}   {'Fusion':<8}   {'Rank':<8}   {'Title':<40}   {'URL':<45}")
        print("-" * 180)
        for row in final_results:
            distance = pack_max_score((row.get("vector_distance"),))
            bm25_score = pack_max_score((row.get("bm25_score"),))
            fusion_score = pack_max_score((row.get("fusion_score"),))
            rank_score = pack_max_score((row.get("rank_score"),))
            title = f"{row['title'][:37]}..." if len(
                row["title"]) >= 40 else row["title"]
            url = f"{row['url'][:42]}..." if len(
                row["url"]) >= 45 else row["url"]
            print(f"{row['id']:<8}   {distance:<8}   {bm25_score:<8}   {fusion_score:<8}   {rank_score:<8}   {title:<40}   {url:<45}")
        # Update query cache
        await upsert_cache_async(query_cache_key, final_results, debug=debug)
    else:
        final_results = []
    packed_results = pack_resp_for_agent(final_results, pack_pubmed_meta)
    request_markdown_priority_for_documents_soon(packed_results)
    return packed_results


# -----------------------------------------------------------------------------
# PubMed Open Access Client Logic Start
# -----------------------------------------------------------------------------

# NCBI IdConverter API
ID_CONVERTER_URL = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
# Europe PMC API
EUROPE_PMC_BASE_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest"
PMC_IDCONV_RATE_LIMIT_KEY = 'pmc_idconv'
PMC_IDCONV_MIN_INTERVAL_SECONDS = 0.5
EUROPE_PMC_RATE_LIMIT_KEY = 'europe_pmc'
EUROPE_PMC_MIN_INTERVAL_SECONDS = 0.5
NCBI_EUTILS_RATE_LIMIT_KEY = 'ncbi_eutils'
NCBI_EUTILS_MIN_INTERVAL_SECONDS = 0.34
PUBMED_XML_FETCH_CONCURRENCY = max(
    1,
    int(os.getenv('PUBMED_XML_FETCH_CONCURRENCY', '4')),
)
_PUBMED_XML_FETCH_SEMAPHORE = asyncio.Semaphore(
    PUBMED_XML_FETCH_CONCURRENCY
)
_PUBMED_XML_LOCK_GUARD = asyncio.Lock()
_PUBMED_XML_LOCKS: dict[str, asyncio.Lock] = {}

# User-agent and email for NCBI compliance (should be configured via env vars ideally, setting defaults here)
TOOL_NAME = "ii-commons-agent"
EMAIL = "agent@ii.inc"  # Replace with actual email if available in env


async def _get_pubmed_xml_lock(pmcid: str) -> asyncio.Lock:
    async with _PUBMED_XML_LOCK_GUARD:
        lock = _PUBMED_XML_LOCKS.get(pmcid)
        if lock is None:
            lock = asyncio.Lock()
            _PUBMED_XML_LOCKS[pmcid] = lock
        return lock


async def fetch_id_conversion(ids: str) -> Optional[dict]:
    """
    Call NCBI ID Converter API to convert between PMID, PMCID, and DOI.
    Returns the first record from the response.
    """
    query_cache_key = {
        "dataset": "source:pubmed_id_conversion",
        "query": ids,
    }

    cached_result = await query_cache_async(query_cache_key)
    if cached_result:
        return cached_result

    params = {
        "tool": TOOL_NAME,
        "email": EMAIL,
        "ids": ids,
        "format": "json"
    }

    async with httpx.AsyncClient(follow_redirects=True) as client:
        try:
            response = await run_upstream_operation(
                UpstreamGateSpec(
                    PMC_IDCONV_RATE_LIMIT_KEY,
                    PMC_IDCONV_MIN_INTERVAL_SECONDS,
                ),
                lambda: client.get(
                    ID_CONVERTER_URL,
                    params=params,
                    timeout=10.0,
                ),
            )
            response.raise_for_status()
            data = response.json()

            if "records" in data and len(data["records"]) > 0:
                record = data["records"][0]
                await upsert_cache_async(query_cache_key, record)
                return record
        except Exception as e:
            print(f"Error converting ID {ids}: {e}")
            return None
    return None


async def resolve_pmid_to_pmcid(pmid: str) -> Optional[str]:
    """
    Resolve a PubMed ID(PMID) to a PubMed Central ID(PMCID).
    """
    pmid = str(pmid).strip()
    if pmid.lower().startswith('pmid:'):
        pmid = pmid[5:]

    record = await fetch_id_conversion(pmid)
    return record.get("pmcid") if record else None


async def resolve_to_pmid(id_type: str, id_value: str) -> Optional[str]:
    """
    Resolve PMCID or DOI to PMID using the ID Converter API.
    """
    if id_type == 'pmid':
        return id_value

    record = await fetch_id_conversion(id_value)
    return record.get("pmid") if record else None


async def fetch_pmc_xml(pmcid: str) -> Optional[str]:
    """
    Fetch the JATS XML content for a given PMCID from Europe PMC.
    """
    if not pmcid.upper().startswith("PMC"):
        pmcid = f"PMC{pmcid}"

    query_cache_key = {
        "dataset": "source:pubmed_xml",
        "query": pmcid,
    }

    cached_result = await query_cache_async(query_cache_key)
    if cached_result:
        return cached_result

    doc_lock = await _get_pubmed_xml_lock(pmcid)
    async with doc_lock:
        cached_result = await query_cache_async(query_cache_key)
        if cached_result:
            return cached_result

        # Cache misses can trigger one Europe PMC request plus several small
        # DB operations for rate gates and query-cache writes. Keep miss
        # concurrency bounded so a grid of document cards cannot exhaust the
        # API process database pool while foreground meta requests are queued.
        async with _PUBMED_XML_FETCH_SEMAPHORE:
            url = f"{EUROPE_PMC_BASE_URL}/{pmcid}/fullTextXML"

            async with httpx.AsyncClient(follow_redirects=True) as client:
                try:
                    response = await run_upstream_operation(
                        UpstreamGateSpec(
                            EUROPE_PMC_RATE_LIMIT_KEY,
                            EUROPE_PMC_MIN_INTERVAL_SECONDS,
                        ),
                        lambda: client.get(url, timeout=30.0),
                    )
                    response.raise_for_status()
                    content = response.text
                    # Basic check if it's valid XML
                    if "<article" in content or "<pmc-articleset>" in content:
                        await upsert_cache_async(query_cache_key, content)
                        return content
                except UpstreamBusyError:
                    raise
                except Exception as e:
                    print(f"Error fetching XML for {pmcid}: {e}")
                    return None
    return None


async def fetch_pmc_pdf_url(pmcid: str) -> Optional[str]:
    """
    Attempt to find a direct PDF URL for a PMCID using Europe PMC API.
    """
    if not pmcid.upper().startswith("PMC"):
        pmcid = f"PMC{pmcid}"

    query_cache_key = {
        "dataset": "source:pubmed_pdf_url",
        "query": pmcid,
    }

    cached_result = await query_cache_async(query_cache_key)
    if cached_result:
        return cached_result

    url = f"{EUROPE_PMC_BASE_URL}/search"
    params = {
        "query": f"PMCID:{pmcid}",
        "resultType": "core",
        "format": "json"
    }

    async with httpx.AsyncClient(follow_redirects=True) as client:
        try:
            response = await run_upstream_operation(
                UpstreamGateSpec(
                    EUROPE_PMC_RATE_LIMIT_KEY,
                    EUROPE_PMC_MIN_INTERVAL_SECONDS,
                ),
                lambda: client.get(
                    url,
                    params=params,
                    timeout=10.0,
                ),
            )
            response.raise_for_status()
            data = response.json()

            result_list = data.get("resultList", {}).get("result", [])
            if result_list:
                result = result_list[0]
                if "fullTextUrlList" in result:
                    for link in result["fullTextUrlList"].get("fullTextUrl", []):
                        pdf_url = None
                        if link.get("documentStyle") == "pdf" and link.get("availability") == "Open access":
                            pdf_url = link.get("url")
                        # Fallback: check for any PDF
                        if link.get("documentStyle") == "pdf":
                            pdf_url = link.get("url")
                        if pdf_url:
                            await upsert_cache_async(query_cache_key, pdf_url)
                            return pdf_url

        except Exception as e:
            print(f"Error fetching PDF URL for {pmcid}: {e}")
            return None
    return None

# -----------------------------------------------------------------------------
# PubMed Open Access Client Logic End
# -----------------------------------------------------------------------------

logger = logging.getLogger(__name__)


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)

# ---------------------------------------------------------------------------
# PubMed OAI harvesting


PUBMED_PMC_DATASET = 'pubmed_pmc'
PUBMED_PMC_FM_DATASET = 'pubmed_pmc_fm'
OAI_ENDPOINT = 'https://pmc.ncbi.nlm.nih.gov/api/oai/v1/mh/'
PMC_METADATA_PREFIX = 'pmc'
PMC_FM_METADATA_PREFIX = 'pmc_fm'
HARVEST_START_DATE = date(2025, 1, 1)
REQUEST_TIMEOUT = (10, 60)
SLEEP_SECONDS = 20
PUBMED_OAI_RATE_LIMIT_KEY = 'pmc_oai'
PUBMED_OAI_MIN_INTERVAL_SECONDS = 3.1
PUBMED_OAI_TOO_MANY_REQUESTS_BACKOFF_SECONDS = 120.0
PUBMED_ARTICLES_TABLE = PUBMED_ARTICLE_TABLE

OAI_NS = {'oai': 'http://www.openarchives.org/OAI/2.0/'}
XML_NS = 'http://www.w3.org/XML/1998/namespace'
XLINK_NS = 'http://www.w3.org/1999/xlink'


@dataclass
class PubMedRecord:
    id: int
    title: str
    abstract: str
    journal: str
    authors: List[str]
    isbn: str
    pub_date_year: Optional[int]
    language: str
    country: str
    publication_types: List[str]
    mesh_headings: List[dict]
    chemicals: List[dict]
    article_ids: List[dict]
    article_ids_flat: Dict[str, str]
    keywords: List[dict] = field(default_factory=list)
    history: List[dict] = field(default_factory=list)
    funding: List[dict] = field(default_factory=list)
    permissions: List[dict] = field(default_factory=list)
    supplementary_materials: List[dict] = field(default_factory=list)
    sections: List[dict] = field(default_factory=list)
    processing_meta: Dict[str, str] = field(default_factory=dict)
    categories: List[str] = field(default_factory=list)
    reference_count: Optional[int] = None
    journal_meta: Dict[str, Any] = field(default_factory=dict)
    pub_dates: Dict[str, str] = field(default_factory=dict)
    citations: List[dict] = field(default_factory=list)
    open_access: Optional[bool] = None
    raw_article_xml: Optional[str] = None


def _normalize_pmcid(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    normalized = value.strip()
    if normalized.lower().startswith('pmc'):
        normalized = normalized[3:]
    return normalized if normalized.isdigit() else None


def _normalize_pmid(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    normalized = ''.join(re.findall(r'\d+', value.strip()))
    return normalized or None


def _normalize_doi(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    normalized = value.strip().lower()
    if normalized.startswith('doi:'):
        normalized = normalized[4:].strip()
    return normalized or None


def _journal_title_hash_key(title: Optional[str]) -> Optional[str]:
    normalized = (title or '').strip()
    if not normalized:
        return None
    digest = hashlib.md5(normalized.upper().encode('utf-8')).hexdigest()
    return digest


def _collect_journal_meta(front: ET.Element, ns: Dict[str, str]) -> Dict[str, Any]:
    meta = {}
    jm = front.find('j:journal-meta', ns)
    if jm is None:
        return meta

    nlm_ta = None
    for jid in jm.findall('j:journal-id', ns):
        jid_type = jid.get('journal-id-type')
        if jid_type == 'nlm-ta':
            nlm_ta = _extract_text(jid)
            break
        elif jid_type == 'iso-abbrev' and not nlm_ta:
            nlm_ta = _extract_text(jid)
    if nlm_ta:
        meta['nlm_ta'] = nlm_ta.strip()

    meta['title'] = _extract_text(
        jm.find('j:journal-title-group/j:journal-title', ns))

    for issn in jm.findall('j:issn', ns):
        pub_type = issn.get('pub-type')
        val = _extract_text(issn)
        if pub_type == 'epub':
            meta['issn_epub'] = val
        elif pub_type == 'ppub':
            meta['issn_ppub'] = val

    pid_node = jm.find('j:journal-id[@journal-id-type="publisher-id"]', ns)
    if pid_node is not None:
        meta['publisher_id'] = _extract_text(pid_node)

    return meta


def _collect_reference_count(
    article_meta: ET.Element,
    ns: Dict[str, str],
) -> Optional[int]:
    counts_node = article_meta.find('j:counts', ns)
    if counts_node is None:
        return None
    node = counts_node.find('j:ref-count', ns)
    if node is None:
        return None
    value = node.get('count')
    if value and value.isdigit():
        count = int(value)
        if count <= MAX_INTEGER:
            return count
    return None


def _merge_citation_targets(citations: List[dict]) -> List[dict]:
    merged: List[dict] = []
    for citation in citations:
        candidate = {
            'pmcid': _normalize_pmcid(citation.get('pmcid')),
            'pmid': _normalize_pmid(citation.get('pmid')),
            'doi': _normalize_doi(citation.get('doi')),
        }
        if not any(candidate.values()):
            continue

        target = None
        for existing in merged:
            if (
                candidate['pmcid'] and existing.get('pmcid') == candidate['pmcid']
                or candidate['pmid'] and existing.get('pmid') == candidate['pmid']
                or candidate['doi'] and existing.get('doi') == candidate['doi']
            ):
                target = existing
                break
        if target is None:
            merged.append(candidate)
            continue
        for key, value in candidate.items():
            if value and not target.get(key):
                target[key] = value
    return merged


def _collect_citations(article: ET.Element, ns: Dict[str, str]) -> List[dict]:
    citations: List[dict] = []
    for ref in article.findall('j:back/j:ref-list//j:ref', ns):
        citation = {'pmcid': None, 'pmid': None, 'doi': None}
        for pub_id in ref.findall('.//j:pub-id', ns):
            id_type = (pub_id.get('pub-id-type') or '').lower()
            value = _extract_text(pub_id)
            if id_type in ('pmc', 'pmcid'):
                citation['pmcid'] = citation['pmcid'] or _normalize_pmcid(value)
            elif id_type == 'pmid':
                citation['pmid'] = citation['pmid'] or _normalize_pmid(value)
            elif id_type == 'doi':
                citation['doi'] = citation['doi'] or _normalize_doi(value)
        citations.append(citation)
    return _merge_citation_targets(citations)


def _collect_pub_date(article_meta: ET.Element, ns: Dict[str, str]) -> Dict[str, str]:
    dates = {}
    for pd in article_meta.findall('j:pub-date', ns):
        pub_type = pd.get('pub-type')
        if not pub_type:
            continue

        year = _extract_text(pd.find('j:year', ns))
        month = _extract_text(pd.find('j:month', ns))
        day = _extract_text(pd.find('j:day', ns))

        if year and year.isdigit():
            parts = [year]
            if month:
                parts.append(month.zfill(2) if month.isdigit() else month)
                if day:
                    parts.append(day.zfill(2) if day.isdigit() else day)
            dates[pub_type] = "-".join(parts)

    return dates


def _collect_categories(article_meta: ET.Element, ns: Dict[str, str]) -> List[str]:
    categories: List[str] = []
    for subj_group in article_meta.findall('j:article-categories/j:subj-group', ns):
        if subj_group.get('subj-group-type') == 'heading':
            for subject in subj_group.findall('j:subject', ns):
                text = _extract_text(subject)
                if text:
                    categories.append(text)
    return categories


def _normalize_whitespace(value: str) -> str:
    return ' '.join(value.split()) if value else ''


def _extract_text(node: Optional[ET.Element]) -> str:
    if node is None:
        return ''
    return _normalize_whitespace(''.join(node.itertext()))


def _collect_namespace(article_node: ET.Element) -> Dict[str, str]:
    tag = article_node.tag
    if tag.startswith('{') and '}' in tag:
        uri = tag[1:tag.index('}')]
        return {'j': uri}
    return {'j': ''}


def _collect_affiliations(article_meta: ET.Element, ns: Dict[str, str]) -> Dict[str, str]:
    affiliations: Dict[str, str] = {}
    for aff in article_meta.findall('j:aff', ns):
        aff_id = aff.get('id') or ''
        parts: List[str] = []
        for child in list(aff):
            if child.tag.endswith('label'):
                continue
            text = _extract_text(child)
            if text:
                parts.append(text)
        if not parts:
            text = _extract_text(aff)
            if text:
                parts.append(text)
        text_value = _normalize_whitespace(', '.join(parts))
        if text_value:
            if aff_id:
                affiliations[aff_id] = text_value
            else:
                affiliations.setdefault('', text_value)
    return affiliations


def _collect_authors(article_meta: ET.Element, ns: Dict[str, str], affiliations: Dict[str, str]) -> List[str]:
    authors: List[str] = []
    for contrib in article_meta.findall('j:contrib-group/j:contrib', ns):
        contrib_type = contrib.get('contrib-type')
        if contrib_type and contrib_type != 'author':
            continue
        name_node = contrib.find('j:name', ns)
        surname = _extract_text(name_node.find(
            'j:surname', ns)) if name_node is not None else ''
        given = _extract_text(name_node.find(
            'j:given-names', ns)) if name_node is not None else ''
        suffix = _extract_text(name_node.find(
            'j:suffix', ns)) if name_node is not None else ''
        name_parts = [part for part in (given, surname) if part]
        name = ' '.join(name_parts)
        if suffix:
            name = f"{name}, {suffix}" if name else suffix
        if not name:
            name = _extract_text(contrib.find('j:string-name', ns))
        if not name:
            continue
        aff_ids = [xref.get('rid') for xref in contrib.findall(
            'j:xref[@ref-type=\"aff\"]', ns) if xref.get('rid')]
        aff_texts: List[str] = []
        for aff_id in aff_ids:
            text = affiliations.get(aff_id)
            if text and text not in aff_texts:
                aff_texts.append(text)
        if not aff_texts and '' in affiliations:
            aff_texts.append(affiliations[''])
        if aff_texts:
            authors.append(f"{name} ({'; '.join(aff_texts)})")
        else:
            authors.append(name)
    return authors


def _extract_country(article_meta: ET.Element, ns: Dict[str, str]) -> str:
    for country_node in article_meta.findall('j:aff/j:country', ns):
        text = _extract_text(country_node)
        if text:
            return text
    return ''


def _extract_issn(front: ET.Element, ns: Dict[str, str]) -> str:
    issn_nodes = front.findall('j:journal-meta/j:issn', ns)
    if not issn_nodes:
        return ''
    preferred: Optional[ET.Element] = None
    for node in issn_nodes:
        if node.get('pub-type') == 'ppub':
            preferred = node
            break
    if preferred is None:
        preferred = issn_nodes[0]
    return _extract_text(preferred)


def _format_pub_date(date_node: ET.Element, ns: Dict[str, str]) -> str:
    year = _extract_text(date_node.find('j:year', ns))
    month = _extract_text(date_node.find('j:month', ns))
    day = _extract_text(date_node.find('j:day', ns))
    if month and len(month) == 1:
        month = month.zfill(2)
    if day and len(day) == 1:
        day = day.zfill(2)
    if year and month and day:
        return f"{year}-{month}-{day}"
    if year and month:
        return f"{year}-{month}"
    if year:
        return year
    return ''


def _extract_pub_date(article_meta: ET.Element, ns: Dict[str, str]) -> str:
    pub_dates = article_meta.findall('j:pub-date', ns)
    if not pub_dates:
        return ''
    priority = ['epub', 'ppub']
    for pub_type in priority:
        for node in pub_dates:
            if node.get('pub-type') == pub_type:
                formatted = _format_pub_date(node, ns)
                if formatted:
                    return formatted
    for node in pub_dates:
        formatted = _format_pub_date(node, ns)
        if formatted:
            return formatted
    return ''


def _extract_abstract(article_meta: ET.Element, ns: Dict[str, str]) -> str:
    abstract_nodes = article_meta.findall('j:abstract', ns)
    paragraphs: List[str] = []
    for abstract_node in abstract_nodes:
        section_paragraphs = []
        for p_node in abstract_node.findall('j:p', ns):
            text = _extract_text(p_node)
            if text:
                section_paragraphs.append(text)
        if not section_paragraphs:
            text = _extract_text(abstract_node)
            if text:
                section_paragraphs.append(text)
        paragraphs.extend(section_paragraphs)
    return '\n\n'.join(paragraphs)


def _normalize_id_type(raw_type: str) -> str:
    mapping = {
        'pmc': 'pmc',
        'pmcid': 'pmc',
        'publisher-id': 'publisher',
        'doi': 'doi',
        'pmid': 'pmid',
        'manuscript-id': 'manuscript',
    }
    raw_type = raw_type.lower()
    return mapping.get(raw_type, raw_type)


def _collect_article_ids(article_ids_node: ET.Element, ns: Dict[str, str]) -> Tuple[List[dict], Dict[str, str]]:
    article_ids: List[dict] = []
    article_ids_flat: Dict[str, str] = {}
    for article_id_node in article_ids_node.findall('j:article-id', ns):
        id_type = _normalize_id_type(article_id_node.get(
            'pub-id-type') or article_id_node.get('id-type') or '')
        value = _extract_text(article_id_node)
        if not id_type or not value:
            continue
        entry = {'IdType': id_type, 'Value': value}
        if id_type not in article_ids_flat:
            article_ids_flat[id_type] = value
        article_ids.append(entry)
    return article_ids, article_ids_flat


def _collect_mesh_headings(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    mesh_headings: List[dict] = []
    for descriptor in article_meta.findall('j:mesh-heading-list/j:mesh-heading', ns):
        descriptor_name = _extract_text(
            descriptor.find('j:descriptor-name', ns))
        if not descriptor_name:
            continue
        qualifier_nodes = descriptor.findall('j:qualifier-name', ns)
        qualifiers = [_extract_text(node)
                      for node in qualifier_nodes if _extract_text(node)]
        mesh_headings.append({
            'DescriptorName': descriptor_name,
            'Qualifiers': qualifiers,
        })
    return mesh_headings


def _collect_chemicals(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    chemicals: List[dict] = []
    for chemical_node in article_meta.findall('j:chemical-list/j:chemical', ns):
        name = _extract_text(chemical_node.find('j:name-of-substance', ns))
        registry = _extract_text(chemical_node.find('j:registry-number', ns))
        if name:
            chemicals.append({
                'Name': name,
                'RegistryNumber': registry,
            })
    return chemicals


def _collect_publication_types(article_meta: ET.Element, ns: Dict[str, str]) -> List[str]:
    pub_types: List[str] = []
    for pub_type in article_meta.findall('j:pub-type', ns):
        text = _extract_text(pub_type)
        if text:
            pub_types.append(text)
    return pub_types


def _collect_language(article_meta: ET.Element) -> str:
    lang = article_meta.get(f'{{{XML_NS}}}lang')
    return lang or ''


def _collect_country_from_affiliations(affiliations: Dict[str, str]) -> str:
    for text in affiliations.values():
        match = re.search(r'([A-Z][A-Z])$', text)
        if match:
            return match.group(1)
    return ''


def _collect_pub_date_year(pub_date: str) -> Optional[int]:
    match = re.match(r'^(\d{4})', pub_date)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


async def fetch_existing_identifiers(pmc_ids: List[str], pm_ids: List[str]) -> Tuple[set, set]:
    conditions: List[str] = []
    params = []
    if pmc_ids:
        conditions.append('pmcid = ANY(%s::bigint[])')
        params.append([
            value for value in (_to_optional_int(item) for item in pmc_ids)
            if value is not None
        ])
    if pm_ids:
        conditions.append('pmid = ANY(%s::bigint[])')
        params.append([
            value for value in (_to_optional_int(item) for item in pm_ids)
            if value is not None
        ])
    if not conditions:
        return set(), set()
    sql = f"SELECT pmcid, pmid FROM {PUBMED_ARTICLES_TABLE} WHERE " + \
        ' OR '.join(conditions)
    rows = await query(sql, tuple(params))
    existing_pmcids = set()
    existing_pmids = set()
    for row in rows:
        pmcid = row.get('pmcid')
        pmid = row.get('pmid')
        if pmcid:
            existing_pmcids.add(str(pmcid))
        if pmid:
            existing_pmids.add(str(pmid))
    return existing_pmcids, existing_pmids


def extract_identifiers(record: PubMedRecord) -> Tuple[str, Optional[str]]:
    article_ids = record.article_ids_flat or {}
    pmcid = article_ids.get('pmc') or article_ids.get(
        'pmcid') or article_ids.get('pmcid-ver')
    pmcid = _normalize_pmcid(pmcid.split('.')[0]) if pmcid else None
    if not pmcid:
        pmcid = str(record.id)
    pmid = _normalize_pmid(article_ids.get('pmid'))
    return pmcid, pmid


def build_dates_json(record: PubMedRecord) -> Optional[Dict[str, str]]:
    result = {
        entry['type']: entry['value']
        for entry in record.history
        if entry.get('type') and entry.get('value')
    }
    if record.pub_dates:
        result.update(record.pub_dates)
    return result or None


PUBMED_DATE_SOURCE_PRIORITY = {
    'epub': 1,
    'ppub': 2,
    'pub': 3,
    'epub-ppub': 4,
    'collection': 5,
    'pmc-release': 6,
    'online': 7,
    'preprint': 8,
    'epreprint': 8,
    'accepted': 9,
    'corrected-typeset': 10,
    'received': 11,
}


def _publish_date_from_parts(
    year: int,
    month: int = 0,
    day: int = 0,
) -> Optional[int]:
    if year < 1700 or year > 2100:
        return None
    if month < 0 or month > 12:
        month = 0
    if month == 0:
        day = 0
    elif day < 0:
        day = 0
    elif day > 0:
        day = min(day, calendar.monthrange(year, month)[1])
    return year * 10000 + month * 100 + day


def _parse_pubmed_publish_date(value: str) -> Optional[int]:
    if not value:
        return None
    parts = re.findall(r'\d+', str(value))
    if not parts or len(parts[0]) < 4:
        return None
    year = int(parts[0][:4])
    month = int(parts[1]) if len(parts) >= 2 and parts[1] else 0
    day = int(parts[2]) if len(parts) >= 3 and parts[2] else 0
    return _publish_date_from_parts(year, month, day)


def infer_pubmed_publish_date(
    pub_dates: Dict[str, str],
    *,
    fallback: Optional[date] = None,
) -> Optional[int]:
    candidates = []
    for source, value in (pub_dates or {}).items():
        publish_date = _parse_pubmed_publish_date(value)
        if not publish_date:
            continue
        day = publish_date % 100
        month = (publish_date // 100) % 100
        precision_rank = 2 if day else (1 if month else 0)
        priority = PUBMED_DATE_SOURCE_PRIORITY.get(source, 99)
        candidates.append((priority, -precision_rank, publish_date))
    if candidates:
        candidates.sort()
        return candidates[0][2]
    if fallback:
        return _publish_date_from_parts(fallback.year, fallback.month, fallback.day)
    return None


def _dedupe_text_values(values: Optional[Sequence[Any]]) -> List[str]:
    normalized: List[str] = []
    seen: set[str] = set()
    for value in values or []:
        if not isinstance(value, str):
            continue
        text = value.strip()
        if text and text not in seen:
            seen.add(text)
            normalized.append(text)
    return normalized


def build_keywords(record: PubMedRecord) -> List[str]:
    keywords: List[str] = []
    for group in record.keywords:
        keywords.extend(group.get('keywords', []))
    return _dedupe_text_values(keywords)


def build_subject_metadata(
    record: PubMedRecord,
) -> tuple[Optional[Dict[str, Any]], List[str]]:
    subjects: Dict[str, Any] = {}
    flat_values: List[str] = []

    def add_flat(values: Sequence[Any]) -> None:
        flat_values.extend(values)

    heading = _dedupe_text_values(record.categories)
    if heading:
        subjects['heading'] = heading
        add_flat(heading)

    keyword_values = build_keywords(record)
    if keyword_values:
        subjects['keywords'] = keyword_values
        add_flat(keyword_values)

    if record.mesh_headings:
        subjects['mesh_headings'] = record.mesh_headings
        for mesh in record.mesh_headings:
            add_flat([mesh.get('DescriptorName')])
            add_flat(mesh.get('Qualifiers') or [])

    publication_types = _dedupe_text_values(record.publication_types)
    if publication_types:
        subjects['publication_types'] = publication_types
        add_flat(publication_types)

    if record.chemicals:
        subjects['chemicals'] = record.chemicals
        for chemical in record.chemicals:
            add_flat([chemical.get('Name')])

    return subjects or None, _dedupe_text_values(flat_values)


def build_funding(
    record: PubMedRecord,
) -> tuple[Optional[List[str]], Optional[List[dict]]]:
    statements = [item.get('statement')
                  for item in record.funding if item.get('statement')]
    funders = record.funding if record.funding else None
    return (statements or None, funders)


def build_permissions(
    record: PubMedRecord,
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str], Optional[str], Optional[str], Optional[Dict[str, Any]]]:
    if not record.permissions:
        extras = record.processing_meta or {}
        return (None, None, None, None, None, None, extras or None)
    primary = record.permissions[0]
    license_text = primary.get('license_text')
    license_href = primary.get('href')
    license_type = primary.get('type')
    copyright_statement = primary.get('copyright_statement')
    copyright_year = primary.get('copyright_year')
    holder = primary.get('copyright_statement')
    extras_payload = {
        'permissions': record.permissions,
        'processing_meta': record.processing_meta,
    }
    return (
        license_text,
        license_href,
        license_type,
        copyright_statement,
        copyright_year,
        holder,
        extras_payload,
    )


def build_article_payload(record: PubMedRecord) -> Dict[str, Any]:
    article_ids = record.article_ids_flat or {}
    pmcid, pmid = extract_identifiers(record)
    doi = normalize_doi(article_ids.get('doi'))
    publisher_id_raw = article_ids.get(
        'publisher-id') or article_ids.get('publisher')
    article_type_raw = record.processing_meta.get(
        'article_type') if record.processing_meta else None
    dates_json = build_dates_json(record)
    subjects, categories = build_subject_metadata(record)
    funding_statements, funders_json = build_funding(record)
    (
        license_text,
        license_href,
        license_type,
        copyright_statement,
        copyright_year,
        holder,
        permissions_extras,
    ) = build_permissions(record)
    supplementary_json = record.supplementary_materials or []
    stored_files_json = record.processing_meta.get(
        'stored_files', []) if record.processing_meta else []
    self_uris_json = record.processing_meta.get(
        'self_uris', []) if record.processing_meta else []
    publish_date = infer_pubmed_publish_date(
        record.pub_dates,
        fallback=date.today(),
    )
    journal_title = record.journal_meta.get('title') or record.journal
    return {
        'pmid': pmid,
        'pmcid': pmcid,
        'doi': doi,
        'publisher_id_raw': publisher_id_raw,
        'article_type_raw': article_type_raw,
        'title': record.title,
        'journal': record.journal,
        'nlm_ta': record.journal_meta.get('nlm_ta'),
        'journal_title': journal_title,
        'abstract': record.abstract,
        'reference_count': record.reference_count or 0,
        'open_access': record.open_access,
        'publish_date': publish_date,
        'pub_year': record.pub_date_year,
        'dates_json': dates_json,
        'language': record.language,
        'country': record.country,
        'isbn': record.isbn,
        'pub_type': record.publication_types,
        'subjects': subjects,
        'categories': categories,
        'funding_statements': funding_statements,
        'funders_json': funders_json,
        'license_text': license_text,
        'license_href': license_href,
        'license_type': license_type,
        'copyright_statement': copyright_statement,
        'copyright_year': copyright_year,
        'holder': holder,
        'permissions_extras': permissions_extras,
        'supplementary_json': supplementary_json,
        'stored_files_json': stored_files_json,
        'self_uris_json': self_uris_json,
        'authors': record.authors,
        'mesh_headings': record.mesh_headings,
        'chemicals': record.chemicals,
        'article_ids_json': record.article_ids,
        'history_json': record.history,
        'funding_map': record.funding,
        'permissions_json': record.permissions,
        'citations': record.citations,
        'raw_record_xml': record.raw_article_xml or '',
    }


async def persist_pubmed_citations(
    by_pmcid: Optional[str],
    citations: List[dict],
) -> None:
    normalized_by_pmcid = _normalize_pmcid(by_pmcid)
    normalized_citations = _merge_citation_targets(citations)
    if not normalized_by_pmcid or not normalized_citations:
        return
    pmcids = [citation.get('pmcid') for citation in normalized_citations]
    pmids = [citation.get('pmid') for citation in normalized_citations]
    dois = [citation.get('doi') for citation in normalized_citations]
    pmcid_values = [_to_optional_int(value) for value in pmcids]
    pmid_values = [_to_optional_int(value) for value in pmids]
    await query(
        build_upsert_pubmed_citations_sql(
            table_name=PUBMED_CITATION_TABLE,
        ),
        (
            _to_optional_int(normalized_by_pmcid),
            pmcid_values,
            pmid_values,
            dois,
        ),
    )


def _collect_keywords(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    keywords: List[dict] = []
    for group in article_meta.findall('j:kwd-group', ns):
        group_type = group.get(
            'kwd-group-type') or group.get(f'{{{XML_NS}}}lang') or ''
        entries = [_extract_text(kwd) for kwd in group.findall('j:kwd', ns)]
        entries = [kw for kw in entries if kw]
        if entries:
            keywords.append({
                'type': group_type,
                'keywords': entries,
            })
    return keywords


def _collect_history_dates(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    history: List[dict] = []
    for date_node in article_meta.findall('j:history/j:date', ns):
        date_type = date_node.get('date-type') or ''
        value = _format_pub_date(date_node, ns)
        if value:
            history.append({
                'type': date_type,
                'value': value,
            })
    return history


def _collect_funding_info(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    funding: List[dict] = []
    for funding_group in article_meta.findall('j:funding-group', ns):
        statement = _extract_text(
            funding_group.find('j:funding-statement', ns))
        award_groups = funding_group.findall('j:award-group', ns)
        if not award_groups and statement:
            funding.append(
                {'statement': statement, 'funder_names': [], 'award_ids': []})
            continue
        for award_group in award_groups:
            funder_names = [_extract_text(
                node) for node in award_group.findall('j:funder-name', ns)]
            funder_names = [name for name in funder_names if name]
            award_ids = [_extract_text(
                node) for node in award_group.findall('j:award-id', ns)]
            award_ids = [award for award in award_ids if award]
            funding.append({
                'statement': statement,
                'funder_names': funder_names,
                'award_ids': award_ids,
            })
    return funding


def _collect_permissions(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    permissions: List[dict] = []
    permissions_root = article_meta.find('j:permissions', ns)
    if permissions_root is None:
        return permissions
    copyright_statement = _extract_text(
        permissions_root.find('j:copyright-statement', ns))
    copyright_year = _extract_text(
        permissions_root.find('j:copyright-year', ns))
    for license_node in permissions_root.findall('j:license', ns):
        href = license_node.get(f'{{{XLINK_NS}}}href')
        license_text = _extract_text(license_node)
        permissions.append({
            'href': href,
            'type': license_node.get('license-type') or '',
            'license_text': license_text,
            'copyright_statement': copyright_statement,
            'copyright_year': copyright_year,
        })
    if not permissions and (copyright_statement or copyright_year):
        permissions.append({
            'href': None,
            'type': '',
            'license_text': '',
            'copyright_statement': copyright_statement,
            'copyright_year': copyright_year,
        })
    return permissions


def _collect_supplementary_materials(article: ET.Element, ns: Dict[str, str]) -> List[dict]:
    materials: List[dict] = []
    for sup in article.findall('j:supplementary-material', ns):
        label = _extract_text(sup.find('j:label', ns))
        caption = _extract_text(sup.find('j:caption', ns))
        href = sup.get(f'{{{XLINK_NS}}}href')
        materials.append({
            'id': sup.get('id') or '',
            'label': label,
            'caption': caption,
            'href': href,
        })
    return materials

def _collect_sections(body: Optional[ET.Element], ns: Dict[str, str]) -> List[dict]:
    sections: List[dict] = []
    if body is None:
        return sections

    def walk_sections(sec: ET.Element) -> dict:
        title = _extract_text(sec.find('j:title', ns))
        label = _extract_text(sec.find('j:label', ns))
        subsection_nodes = sec.findall('j:sec', ns)
        return {
            'id': sec.get('id') or '',
            'label': label,
            'title': title,
            'subsections': [walk_sections(sub) for sub in subsection_nodes],
        }

    for sec in body.findall('j:sec', ns):
        sections.append(walk_sections(sec))
    return sections


def _collect_processing_meta(proc_node: Optional[ET.Element]) -> Dict[str, str]:
    if proc_node is None:
        return {}
    meta: Dict[str, str] = {}
    for child in list(proc_node):
        tag = child.tag.split('}')[-1]
        meta[tag] = _extract_text(child)
    return meta


def _collect_open_access(set_specs: Sequence[str]) -> Optional[bool]:
    normalized = {spec.strip() for spec in set_specs if spec.strip()}
    if not normalized:
        return None
    return 'pmc-open' in normalized


class PubMedOAIHarvester(BaseOAIHarvester[PubMedRecord]):
    def __init__(
        self,
        *,
        dataset_name: str,
        metadata_prefix: str,
        debug_prefix: str,
    ) -> None:
        super().__init__(
            dataset_name=dataset_name,
            oai_endpoint=OAI_ENDPOINT,
            harvest_start_date=HARVEST_START_DATE,
            metadata_prefix=metadata_prefix,
            request_timeout=REQUEST_TIMEOUT,
            sleep_seconds=SLEEP_SECONDS,
            logger=logger,
            debug_prefix=debug_prefix,
            request_rate_limit_key=PUBMED_OAI_RATE_LIMIT_KEY,
            request_min_interval_seconds=PUBMED_OAI_MIN_INTERVAL_SECONDS,
            too_many_requests_backoff_seconds=(
                PUBMED_OAI_TOO_MANY_REQUESTS_BACKOFF_SECONDS
            ),
        )

    def parse_oai_response(
        self,
        xml_text: str,
    ) -> Tuple[List[PubMedRecord], Optional[str]]:
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            raise RuntimeError(f'Unable to parse OAI response: {exc}')

        error = root.find('oai:error', OAI_NS)
        if error is not None:
            code = error.get('code', 'unknown')
            message = error.text or ''
            if code == 'noRecordsMatch':
                return [], None
            raise RuntimeError(f'OAI error {code}: {message.strip()}')

        list_records = root.find('oai:ListRecords', OAI_NS)
        if list_records is None:
            return [], None

        records: List[PubMedRecord] = []
        for record_node in list_records.findall('oai:record', OAI_NS):
            header = record_node.find('oai:header', OAI_NS)
            if header is None or header.get('status') == 'deleted':
                continue
            set_specs = [
                (node.text or '').strip()
                for node in header.findall('oai:setSpec', OAI_NS)
                if (node.text or '').strip()
            ]
            open_access = _collect_open_access(set_specs)
            metadata = record_node.find('oai:metadata', OAI_NS)
            if metadata is None:
                continue
            article = None
            for child in list(metadata):
                if child.tag.endswith('article'):
                    article = child
                    break
            if article is None:
                for node in metadata.iter():
                    if node.tag.endswith('article'):
                        article = node
                        break
            if article is None:
                continue
            ns = _collect_namespace(article)
            front = article.find('j:front', ns)
            if front is None:
                continue
            article_meta = front.find('j:article-meta', ns)
            if article_meta is None:
                continue
            article_id_node = None
            for node in article_meta.findall('j:article-id', ns):
                id_type = (node.get('pub-id-type')
                           or node.get('id-type') or '').lower()
                if id_type in ('pmc', 'pmcid'):
                    article_id_node = node
                    break
            if article_id_node is None:
                article_id_node = article_meta.find('j:article-id', ns)
            if article_id_node is None:
                continue
            pmcid_raw = _extract_text(article_id_node)
            if not pmcid_raw:
                continue
            pmcid_str = pmcid_raw.strip()
            if pmcid_str.lower().startswith('pmc'):
                pmcid_str = pmcid_str[3:]
            if not pmcid_str.isdigit():
                continue
            pmcid = int(pmcid_str)

            title = _extract_text(article_meta.find(
                'j:title-group/j:article-title', ns))
            abstract = _extract_abstract(article_meta, ns)
            affiliations = _collect_affiliations(article_meta, ns)
            authors = _collect_authors(article_meta, ns, affiliations)
            journal = _extract_text(front.find(
                'j:journal-meta/j:journal-title-group/j:journal-title', ns))
            isbn = _extract_issn(front, ns)
            pub_date_str = _extract_pub_date(article_meta, ns)
            language = _collect_language(article_meta)
            country = _extract_country(
                article_meta, ns) or _collect_country_from_affiliations(affiliations)
            publication_types = _collect_publication_types(article_meta, ns)
            mesh_headings = _collect_mesh_headings(article_meta, ns)
            chemicals = _collect_chemicals(article_meta, ns)
            article_ids, article_ids_flat = _collect_article_ids(
                article_meta, ns)
            pub_date_year = _collect_pub_date_year(pub_date_str)
            keywords = _collect_keywords(article_meta, ns)
            history = _collect_history_dates(article_meta, ns)
            funding = _collect_funding_info(article_meta, ns)
            permissions = _collect_permissions(article_meta, ns)
            supplementary = _collect_supplementary_materials(article, ns)
            categories = _collect_categories(article_meta, ns)
            reference_count = _collect_reference_count(article_meta, ns)
            journal_meta = _collect_journal_meta(front, ns)
            pub_dates_map = _collect_pub_date(article_meta, ns)
            body = article.find('j:body', ns)
            sections = _collect_sections(body, ns)
            citations = _collect_citations(article, ns)
            processing_meta = _collect_processing_meta(
                article.find('j:processing-meta', ns))
            raw_article_xml = (
                ET.tostring(article, encoding='unicode')
                if body is not None else None
            )

            records.append(PubMedRecord(
                id=pmcid,
                title=title,
                abstract=abstract,
                journal=journal,
                authors=authors,
                isbn=isbn,
                pub_date_year=pub_date_year,
                language=language,
                country=country,
                publication_types=publication_types,
                mesh_headings=mesh_headings,
                chemicals=chemicals,
                article_ids=article_ids,
                article_ids_flat=article_ids_flat,
                keywords=keywords,
                history=history,
                funding=funding,
                permissions=permissions,
                supplementary_materials=supplementary,
                sections=sections,
                processing_meta=processing_meta,
                categories=categories,
                reference_count=reference_count,
                journal_meta=journal_meta,
                pub_dates=pub_dates_map,
                citations=citations,
                open_access=open_access,
                raw_article_xml=raw_article_xml,
            ))

        if GlobalConfig.DRYRUN:
            if records:
                preview = records[:3]
                for record in preview:
                    print('[Dryrun] PubMed record', json.dumps(
                        self.serialize_record(record), ensure_ascii=False))
                if len(records) > len(preview):
                    print(
                        f'[Dryrun] PubMed records fetched: {len(records)} (showing first {len(preview)})')
            else:
                print('[Dryrun] PubMed records fetched: 0')

        resumption_node = list_records.find('oai:resumptionToken', OAI_NS)
        if resumption_node is not None:
            token_text = (resumption_node.text or '').strip()
            if token_text:
                log_fn = logger.debug if GlobalConfig.DRYRUN else logger.info
                log_fn('Received resumption token for PubMed: %s', token_text)
                if GlobalConfig.DRYRUN:
                    print('[Dryrun] Received resumption token', json.dumps({
                        'token': token_text,
                    }, ensure_ascii=False))
                return records, token_text
        if GlobalConfig.DRYRUN:
            print('[Dryrun] Parsed PubMed records', len(records))
        return records, None

    async def persist_records(
        self,
        records: List[PubMedRecord],
        operations: Optional[List[dict]] = None,
    ) -> Tuple[int, int, int]:
        if not records:
            return 0, 0, 0

        pmcid_list: List[str] = []
        pmid_list: List[str] = []
        extracted: List[Tuple[str, Optional[str]]] = []
        for record in records:
            pmcid, pmid = extract_identifiers(record)
            pmcid_list.append(pmcid)
            if pmid:
                pmid_list.append(pmid)
            extracted.append((pmcid, pmid))

        existing_pmcids, existing_pmids = await fetch_existing_identifiers(
            pmcid_list, pmid_list)

        # Identify unique journals in this batch.
        unique_journals = {}
        for record in records:
            if record.journal_meta:
                key = (
                    record.journal_meta.get('nlm_ta')
                    or record.journal_meta.get('title')
                )
                if key:
                    unique_journals[key] = record.journal_meta

        for key, meta in unique_journals.items():
            nlm_ta = meta.get('nlm_ta')
            title = meta.get('title')
            if not nlm_ta and title:
                rows = await query(
                    'SELECT nlm_ta::text AS nlm_ta '
                    f'FROM {PUBMED_JOURNALS_TABLE} '
                    'WHERE title = %s '
                    'ORDER BY nlm_ta::text LIMIT 1',
                    (title,),
                )
                row = rows[0] if rows else None
                if row:
                    nlm_ta = row['nlm_ta']
                else:
                    nlm_ta = _journal_title_hash_key(title)
                if nlm_ta:
                    meta['nlm_ta'] = nlm_ta
            if not nlm_ta:
                continue

            sql_journal = build_upsert_pubmed_journal_sql(
                table_name=PUBMED_JOURNALS_TABLE,
            )
            try:
                await query(sql_journal, (
                    nlm_ta,
                    meta.get('title'),
                    meta.get('issn_epub'),
                    meta.get('issn_ppub'),
                    meta.get('publisher_id'),
                ))
            except Exception as e:
                logger.warning(f"Failed to upsert journal {nlm_ta}: {e}")

        inserted = 0
        updated = 0
        skipped = 0
        for (pmcid, pmid), record in zip(extracted, records):
            try:
                payload = build_article_payload(record)

                if GlobalConfig.DRYRUN:
                    print('[Dryrun] Would upsert article', pmcid)
                    if operations is not None:
                        operations.append(
                            {
                                'action': 'upsert_pubmed_oai_metadata',
                                'payload': payload,
                            }
                        )
                    if pmcid in existing_pmcids or (
                        pmid and pmid in existing_pmids
                    ):
                        updated += 1
                    else:
                        existing_pmcids.add(pmcid)
                        if pmid:
                            existing_pmids.add(pmid)
                        inserted += 1
                    continue

                open_access_observed = payload['open_access'] is not None
                sql_article = build_upsert_pubmed_article_sql(
                    table_name=PUBMED_ARTICLE_TABLE,
                    open_access_observed=open_access_observed,
                )

                article_values = [
                    payload['pmcid'],
                    payload['pmid'],
                    payload['doi'],
                    payload['title'],
                    payload['nlm_ta'],
                    payload['journal_title'],
                    payload['isbn'],
                    Jsonb(payload['dates_json'])
                    if payload['dates_json'] else None,
                    Jsonb(payload['subjects'])
                    if payload['subjects'] else None,
                    payload['categories'],
                    payload['abstract'],
                    payload['authors'],
                    payload['reference_count'],
                ]
                if open_access_observed:
                    article_values.append(payload['open_access'])
                article_values.extend([
                    payload['publish_date'],
                    payload['funding_statements'],
                    Jsonb(payload['funders_json'])
                    if payload['funders_json'] else None,
                    payload['license_text'],
                    payload['license_href'],
                    payload['license_type'],
                    payload['copyright_statement'],
                    payload['copyright_year'],
                    payload['holder'],
                    Jsonb(payload['permissions_extras'])
                    if payload['permissions_extras'] else None,
                    Jsonb(payload['stored_files_json'])
                    if payload['stored_files_json'] else None,
                    Jsonb(payload['self_uris_json'])
                    if payload['self_uris_json'] else None,
                    Jsonb(payload['supplementary_json'])
                    if payload['supplementary_json'] else None,
                ])
                await query(sql_article, article_values)
                await persist_pubmed_citations(
                    payload['pmcid'],
                    payload['citations'],
                )
                try:
                    await self.cache_record_markdown(record)
                except Exception as exc:
                    logger.warning(
                        'Unable to cache PubMed markdown for PMC%s: %s',
                        payload['pmcid'],
                        exc,
                    )

                if pmcid in existing_pmcids or (pmid and pmid in existing_pmids):
                    updated += 1
                else:
                    existing_pmcids.add(pmcid)
                    if pmid:
                        existing_pmids.add(pmid)
                    inserted += 1
            except Exception as exc:
                skipped += 1
                logger.warning('Skipping PubMed %s due to %s', record.id, exc)
        return inserted, updated, skipped

    async def cache_record_markdown(self, record: PubMedRecord) -> None:
        del record

    def serialize_record(self, record: PubMedRecord) -> dict:
        return asdict(record)


class PubMedPMCOAIHarvester(PubMedOAIHarvester):
    def __init__(self) -> None:
        super().__init__(
            dataset_name=PUBMED_PMC_DATASET,
            metadata_prefix=PMC_METADATA_PREFIX,
            debug_prefix='PubMedPMC',
        )

    async def cache_record_markdown(self, record: PubMedRecord) -> None:
        if not record.raw_article_xml:
            return
        pmcid, _ = extract_identifiers(record)
        standard_id = _pubmed_standard_markdown_id_from_pmcid(pmcid)
        await _cache_pubmed_markdown_xml(standard_id, record.raw_article_xml)


class PubMedPMCFMOAIHarvester(PubMedOAIHarvester):
    def __init__(self) -> None:
        super().__init__(
            dataset_name=PUBMED_PMC_FM_DATASET,
            metadata_prefix=PMC_FM_METADATA_PREFIX,
            debug_prefix='PubMedPMCFM',
        )


def build_pubmed_oai_harvesters() -> List[PubMedOAIHarvester]:
    return [
        PubMedPMCOAIHarvester(),
        PubMedPMCFMOAIHarvester(),
    ]

if __name__ == "__main__":
    from lib.env import load_root_env

    load_root_env()
    asyncio.run(query_pubmed(
        "type 2 diabetes", config=QueryConfigurationPubMed(
            date_range_start=20150101
        )))


__all__ = [
    "DEFAULT_DATE_RANGE_END",
    "DEFAULT_DATE_RANGE_START",
    "HARVEST_START_DATE",
    "MAX_DATE_RANGE",
    "MAX_REFERENCE_COUNT",
    "MAX_RERANK_INPUT_LEN",
    "MAX_SUBQUERY_COUNT",
    "MIN_DATE_RANGE",
    "PUBMED_ARTICLE_TABLE",
    "PUBMED_VECTOR_COLUMN",
    "QueryConfigurationPubMed",
    "PubMedOAIHarvester",
    "PubMedPMCOAIHarvester",
    "PubMedPMCFMOAIHarvester",
    "PubMedRecord",
    "build_pubmed_oai_harvesters",
    "expand_markdown_placeholders",
    "fetch_pubmed_markdown_by_id_for_analysis",
    "fetch_pubmed_markdown_by_id_for_view",
    "fetch_pubmed_text_xml",
    "fetch_pmc_pdf_url",
    "get_pubmed_article_info_by_id",
    "get_pubmed_knowledge_cutoff_date",
    "get_pubmed_source_meta_by_id",
    "query_pubmed",
]
