import asyncio
import calendar
import hashlib
import json
import logging
import os
import re
import httpx
import xml.etree.ElementTree as ET

from lib.bm25_backend import (
    bm25_candidate_k,
    build_keyword_query,
    BM25_QUERY_FOLD_DIACRITICS,
    BM25_QUERY_LOWERCASE,
    BM25_QUERY_STEM_ENGLISH,
)
from lib.env import GlobalConfig
from lib.db import SUB_QUERY_COUNT, execute_query, query
from lib.jats import jats_to_markdown
from lib.ai import (
    refine_query,
    rerank,
    text_encode,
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
from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, ConfigDict
from psycopg.types.json import Jsonb
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple, Union

from lib.retrieval import (
    DEFAULT_RESULTS, MAX_AUTHORS_AND_ORGS, MAX_DISTANCE, MAX_RERANK_INPUT_LEN,
    MAX_RESULTS, MAX_SCORE, MAX_SUBQUERY_COUNT, RERANK_FACTOR,
    SCORING_YEAR_RANGE, download_resource, get_public_base_url,
    normalize_identifier, pack_max_score, pack_resp_for_agent,
    parse_identifier,
    perform_bm25_search as _perform_bm25_search,
    perform_embedding_search as _perform_embedding_search,
    query_cache_async,
    unaccent, upsert_cache_async,
)
from lib.schema import index_name, table_name
from lib.upstream import UpstreamGateSpec, run_upstream_operation
# table names
PUBMED_ARTICLE_TABLE = table_name('data_pubmed')
PUBMED_CITATION_TABLE = table_name('data_pubmed_citation')
PUBMED_JOURNALS_TABLE = table_name('data_pubmed_journals')
PUBMED_VECTOR_COLUMN = "vector"
PUBMED_TITLE_BM25_INDEX = index_name('data_pubmed__title__bm25_idx')
PUBMED_ABSTRACT_BM25_INDEX = index_name('data_pubmed__abstract__bm25_idx')
PUBMED_INTRODUCTION_BM25_INDEX = index_name(
    'data_pubmed__introduction__bm25_idx'
)

# data features
PUBMED = 'pubmed'
MAX_REFERENCE_COUNT = 200
MAX_SMALLINT = 32767
MIN_PUBLISH_DATE = 17000100
MAX_PUBLISH_DATE = 21001231
DEFAULT_DATE_RANGE_START = 0
DEFAULT_DATE_RANGE_END = 0
MIN_DATE_RANGE = 0
MAX_DATE_RANGE = 99991231

# default weights
TITLE_BM25_WEIGHT = 0.2
ABSTRACT_BM25_WEIGHT = 0.2
INTRODUCTION_BM25_WEIGHT = 0.1
ABSTRACT_VECTOR_WEIGHT = 0.2
INTRODUCTION_VECTOR_WEIGHT = 0.2
DATE_WEIGHT = 0.1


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
    filters: list[str] = []
    values: list = []
    start_date = range_value_to_date(date_range_start)
    end_date = range_value_to_date(date_range_end)
    if start_date or end_date:
        if start_date and end_date and start_date > end_date:
            raise ValueError(
                "date_range_start must be less than or equal to date_range_end")
        publish_date_expr = f"{article_alias}.publish_date"
        filters.append(
            f"{publish_date_end_sql(publish_date_expr)} >= %s "
            f"AND {publish_date_start_sql(publish_date_expr)} <= %s"
        )
        values.extend([start_date or date.min, end_date or date.max])
        requires_day_precision = any(
            precision == "day" for precision in (date_range_start_precision, date_range_end_precision)
        )
        if requires_day_precision:
            filters.append(f"{publish_date_day_sql(publish_date_expr)} <> 0")
    normalized_categories = normalize_categories(categories)
    if normalized_categories:
        filters.append(
            f"COALESCE({article_alias}.categories, ARRAY[]::text[]) && %s"
        )
        values.append(normalized_categories)
    journals = assert_journal(journal)
    if journals:
        filters.append(
            "(" + " OR ".join([
                f"COALESCE({article_alias}.journal_title::text, '') ILIKE %s"
                for _ in journals
            ]) + ")")
        values.extend([f"%{name}%" for name in journals])
    filter_sql = " AND ".join(filters) if filters else "TRUE"
    return filter_sql, values


def template_fetch_pubmed_article_info(
    ids: list,
    id_type: Literal["id", "pmid", "pmcid", "doi"] = "id",
) -> tuple:
    if not ids:
        raise ValueError("ids must not be empty")
    column_map = {
        "id": ("a.pmcid", "bigint"),
        "pmid": ("a.pmid", "bigint"),
        "pmcid": ("a.pmcid", "bigint"),
        "doi": ("a.doi", "text"),
    }
    column_name, data_type = column_map[id_type]
    if data_type == "bigint":
        normalized_ids = _normalize_numeric_ids(ids, id_type)
    else:
        normalized_ids = [normalize_identifier(PUBMED, id_type, i) for i in ids]
    publish_date = "a.publish_date"
    sql = f"""WITH input_ids AS (
        SELECT UNNEST(%s::{data_type}[]) AS match_value
    )
    SELECT a.pmcid AS id,
        a.pmid,
        a.pmcid,
        a.doi,
        a.article_uuid::text AS hash,
        a.title,
        COALESCE(a.abstract, '') AS abstract,
        COALESCE(a.introduction, '') AS introduction,
        COALESCE(a.categories, ARRAY[]::text[]) AS categories,
        a.publish_date,
        {publish_date_year_sql(publish_date)} AS pub_date_year,
        (a.publish_date / 100)::integer AS pub_date_year_month,
        a.publish_date AS pub_date_yyyymmdd,
        {publish_date_start_sql(publish_date)} AS pub_date_first_day,
        {publish_date_end_sql(publish_date)} AS pub_date_last_day,
        NULL::text AS pub_date_source,
        {publish_date_month_sql(publish_date)} AS pub_date_month,
        {publish_date_day_sql(publish_date)} AS pub_date_day,
        COALESCE(a.reference_count, 0) AS reference_count,
        COALESCE(a.journal_title::text, '') AS journal,
        COALESCE(a.authors, ARRAY[]::text[]) AS authors
        FROM {PUBMED_ARTICLE_TABLE} AS a
        JOIN input_ids AS ids ON {column_name} = ids.match_value"""
    return sql, (normalized_ids,)


def template_vector_search_pubmed(
    table_name: str,
    e: any,
    categories: Optional[list[str]] = None,
    journal: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = DEFAULT_DATE_RANGE_END,
    date_range_start_precision: Optional[str] = None,
    date_range_end_precision: Optional[str] = None,
) -> tuple:
    filter_sql, filter_values = template_filter(
        categories=categories,
        journal=journal,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        date_range_start_precision=date_range_start_precision,
        date_range_end_precision=date_range_end_precision,
        article_alias="art",
    )
    sql = f"""SELECT art.pmcid AS id,
        (art.{PUBMED_VECTOR_COLUMN} <-> %s::vector::halfvec)
        AS vector_distance
        FROM {table_name} AS art
        WHERE art.{PUBMED_VECTOR_COLUMN} IS NOT NULL
        AND {filter_sql}
        ORDER BY (
            art.{PUBMED_VECTOR_COLUMN} <-> %s::vector::halfvec
        ) ASC OFFSET %s LIMIT %s"""
    values = [e, *filter_values, e, 0, SUB_QUERY_COUNT]
    return sql, tuple(values)
def template_bm25_search_pubmed_title(
    table_name: str,
    b: any,
    categories: Optional[list[str]] = None,
    journal: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = DEFAULT_DATE_RANGE_END,
    date_range_start_precision: Optional[str] = None,
    date_range_end_precision: Optional[str] = None,
) -> tuple:
    filter_sql, filter_values = template_filter(
        categories=categories,
        journal=journal,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        date_range_start_precision=date_range_start_precision,
        date_range_end_precision=date_range_end_precision,
        article_alias="art",
    )
    if not b and filter_sql:
        sql = f"""SELECT art.pmcid AS id, 0 AS title_bm25_score
            FROM {table_name} AS art
            WHERE {filter_sql}
            ORDER BY art.pmcid DESC OFFSET %s LIMIT %s"""
        values = [*filter_values, 0, SUB_QUERY_COUNT]
        return sql, tuple(values)
    query_text = build_keyword_query(b, base_weight=1.0)
    candidate_k = bm25_candidate_k(SUB_QUERY_COUNT)
    values = [query_text, candidate_k, *filter_values, 0, SUB_QUERY_COUNT]
    sql = f"""WITH bm25_hits AS (
        SELECT h.ctid, h.score
        FROM psql_bm25s_query_hits(
            '{PUBMED_TITLE_BM25_INDEX}'::regclass,
            %s,
            %s,
            NULL,
            {str(BM25_QUERY_LOWERCASE).upper()},
            NULL,
            {str(BM25_QUERY_STEM_ENGLISH).upper()},
            {str(BM25_QUERY_FOLD_DIACRITICS).upper()}
        ) AS h
    )
        SELECT art.pmcid AS id, bm25_hits.score AS title_bm25_score
        FROM bm25_hits
        JOIN {table_name} AS art ON art.ctid = bm25_hits.ctid
        WHERE {filter_sql}
        ORDER BY title_bm25_score DESC, art.pmcid OFFSET %s LIMIT %s"""
    return sql, tuple(values)


def template_bm25_search_pubmed_abstract(
    table_name: str,
    b: any,
    categories: Optional[list[str]] = None,
    journal: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = DEFAULT_DATE_RANGE_END,
    date_range_start_precision: Optional[str] = None,
    date_range_end_precision: Optional[str] = None,
) -> tuple:
    filter_sql, filter_values = template_filter(
        categories=categories,
        journal=journal,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        date_range_start_precision=date_range_start_precision,
        date_range_end_precision=date_range_end_precision,
        article_alias="art",
    )
    query_text = build_keyword_query(b, base_weight=1.0)
    candidate_k = bm25_candidate_k(SUB_QUERY_COUNT)
    values = [query_text, candidate_k, *filter_values, 0, SUB_QUERY_COUNT]
    sql = f"""WITH bm25_hits AS (
        SELECT h.ctid, h.score
        FROM psql_bm25s_query_hits(
            '{PUBMED_ABSTRACT_BM25_INDEX}'::regclass,
            %s,
            %s,
            NULL,
            {str(BM25_QUERY_LOWERCASE).upper()},
            NULL,
            {str(BM25_QUERY_STEM_ENGLISH).upper()},
            {str(BM25_QUERY_FOLD_DIACRITICS).upper()}
        ) AS h
    )
        SELECT art.pmcid AS id,
        bm25_hits.score AS abstract_bm25_score
        FROM bm25_hits
        JOIN {table_name} AS art ON art.ctid = bm25_hits.ctid
        WHERE {filter_sql}
        ORDER BY abstract_bm25_score DESC, art.pmcid OFFSET %s LIMIT %s"""
    return sql, tuple(values)


def template_bm25_search_pubmed_introduction(
    table_name: str,
    b: any,
    categories: Optional[list[str]] = None,
    journal: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = DEFAULT_DATE_RANGE_END,
    date_range_start_precision: Optional[str] = None,
    date_range_end_precision: Optional[str] = None,
) -> tuple:
    filter_sql, filter_values = template_filter(
        categories=categories,
        journal=journal,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        date_range_start_precision=date_range_start_precision,
        date_range_end_precision=date_range_end_precision,
        article_alias="intro",
    )
    query_text = build_keyword_query(b, base_weight=1.0)
    candidate_k = bm25_candidate_k(SUB_QUERY_COUNT)
    values = [query_text, candidate_k, *filter_values, 0, SUB_QUERY_COUNT]
    sql = f"""WITH bm25_hits AS (
        SELECT h.ctid, h.score
        FROM psql_bm25s_query_hits(
            '{PUBMED_INTRODUCTION_BM25_INDEX}'::regclass,
            %s,
            %s,
            NULL,
            {str(BM25_QUERY_LOWERCASE).upper()},
            NULL,
            {str(BM25_QUERY_STEM_ENGLISH).upper()},
            {str(BM25_QUERY_FOLD_DIACRITICS).upper()}
        ) AS h
    )
        SELECT intro.pmcid AS id,
        bm25_hits.score AS introduction_bm25_score
        FROM bm25_hits
        JOIN {table_name} AS intro ON intro.ctid = bm25_hits.ctid
        WHERE {filter_sql}
        ORDER BY introduction_bm25_score DESC, intro.pmcid OFFSET %s LIMIT %s"""
    return sql, tuple(values)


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


def get_pub_date_score(pub_date_year: Optional[int]):
    pub_date_year = pub_date_year or 0
    today = date.today()
    start_date = today - relativedelta(years=SCORING_YEAR_RANGE)
    min_pub_year = start_date.year
    max_pub_year = today.year
    return max(0, min(1,
                      (pub_date_year - min_pub_year) /
                      (max_pub_year - min_pub_year)
                      ))


def fusion_sort_key(
    result,
    title_bm25_weight=TITLE_BM25_WEIGHT,
    abstract_bm25_weight=ABSTRACT_BM25_WEIGHT,
    introduction_bm25_weight=INTRODUCTION_BM25_WEIGHT,
    abstract_vector_weight=ABSTRACT_VECTOR_WEIGHT,
    introduction_vector_weight=INTRODUCTION_VECTOR_WEIGHT,
    date_weight=DATE_WEIGHT,
    vector_weight: Optional[float] = None,
):
    title_bm25_score = result.get("title_bm25_score") or 0
    abstract_bm25_score = result.get("abstract_bm25_score") or 0
    introduction_bm25_score = result.get("introduction_bm25_score") or 0
    vector_distance = result.get("vector_distance")
    if vector_distance is None:
        vector_distance = MAX_DISTANCE
    normalized_title_bm25_score = title_bm25_score / MAX_SCORE
    normalized_abstract_bm25_score = abstract_bm25_score / MAX_SCORE
    normalized_introduction_bm25_score = introduction_bm25_score / MAX_SCORE
    normalized_vector_distance = 1 - (vector_distance / MAX_DISTANCE)
    if vector_weight is None:
        vector_weight = abstract_vector_weight + introduction_vector_weight
    fusion_score = (
        title_bm25_weight * normalized_title_bm25_score
        + abstract_bm25_weight * normalized_abstract_bm25_score
        + introduction_bm25_weight * normalized_introduction_bm25_score
        + vector_weight * normalized_vector_distance
        + date_weight * (result.get("date_score") or 0)
    )
    return fusion_score


def _format_pubmed_pub_date(meta: dict) -> str:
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


def pack_pubmed_meta(meta: dict) -> dict:
    hash_value = meta.get('hash') or ''
    pmcid = str(meta.get('pmcid') or meta.get('id') or '').strip()
    if pmcid.upper().startswith('PMC'):
        pmcid = pmcid[3:]
    pmid = str(meta.get('pmid') or '').strip()
    if pmid.upper().startswith('PMID'):
        pmid = pmid[4:].lstrip(':').strip()
    id = f'pubmed:PMC{pmcid}' if pmcid else ''
    if not id and pmid:
        id = f'pubmed:PMID{pmid}'
    url_source = meta.get('url') or ''
    base_url = get_public_base_url()
    url_ii = f"{base_url}/documents/{id}" if id else ''
    url_markdown = f"{base_url}/api/markdown/plain/{id}" if id else ''
    return {
        'id': id,
        'doi': meta.get('doi') or '',
        'title': meta.get('title') or '',
        'abstract': meta.get('abstract') or '',
        'introduction': meta.get('introduction') or '',
        'authors': meta.get('authors') or [],
        'organizations': [],
        'categories': meta.get('categories') or [],
        'pub_date': _format_pubmed_pub_date(meta),
        'journal': meta.get('journal') or '',
        'license': '',
        'reference_count': meta.get('reference_count') or 0,
        'url_ii': url_ii,
        'url_source': url_source,
        'url_markdown': url_markdown,
        'extended': {
            '_id': pmcid,
            'hash': hash_value,
            'pmid': pmid,
            'pmcid': pmcid,
        },
    }


async def get_pubmed_source_meta_by_id(identifier: str) -> Optional[dict]:
    """
    Fetch PubMed article metadata using NCBI E-utilities (efetch).
    Supports unified identifiers like pubmed:PMC123 and pubmed:PMID123.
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
                        doi = aid.text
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
            'hash': '',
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
            'url': f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            'license': '',
        }

        packed_meta = pack_pubmed_meta(meta)

        # Override fields
        base_url = get_public_base_url()
        unified_id = (
            f'pubmed:PMC{id_value}'
            if id_type == 'pmcid'
            else f'pubmed:PMID{id_value}'
        )

        packed_meta['id'] = unified_id
        packed_meta['url_ii'] = f"{base_url}/documents/{unified_id}"
        packed_meta['url_markdown'] = f"{base_url}/api/markdown/plain/{unified_id}"

        print(f'✈️ OTF PubMed Meta fetched: {unified_id}')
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
        _, id_type, _ = parse_identifier(ids[0])
        ids = [parse_identifier(id)[2] for id in ids]
    sql, values = template_fetch_pubmed_article_info(ids, id_type)
    res = await execute_query(sql, values)
    for r in res:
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
            r["url"] = f"https://www.ncbi.nlm.nih.gov/pmc/articles/?term={r['id']}"
        r["categories"] = list(dict.fromkeys(r["categories"]))
        for field in ("pub_date_first_day", "pub_date_last_day"):
            value = r.get(field)
            if isinstance(value, date):
                r[field] = value.isoformat()
    if not raw:
        res = [pack_pubmed_meta(r) for r in res]
    res = res if multiple else (res[0] if res else None)
    if res == None and not multiple and id_type in ("pmcid", "pmid"):
        prefix = 'PMC' if id_type == 'pmcid' else 'PMID'
        res = await get_pubmed_source_meta_by_id(f"pubmed:{prefix}{ids[0]}")
    return res


def _format_author_list(authors: Optional[list[str]]) -> str:
    if not authors:
        return ""
    if len(authors) > MAX_AUTHORS_AND_ORGS:
        return ", ".join(authors[:MAX_AUTHORS_AND_ORGS]) + ", ..."
    return ", ".join(authors)


def build_pubmed_markdown(article: dict) -> str:
    assembled: list[str] = []
    title = (article.get("title") or "").strip()
    if title:
        assembled.append(f"# {title}")
    metadata_lines: list[str] = []
    authors = _format_author_list(article.get("authors"))
    if authors:
        metadata_lines.append(f"**Authors:** {authors}")
    journal = article.get("journal")
    if journal:
        metadata_lines.append(f"**Journal:** {journal}")
    pub_year = article.get("pub_date_year")
    if pub_year:
        metadata_lines.append(f"**Publication Year:** {pub_year}")
    doi = article.get("doi")
    if doi:
        metadata_lines.append(f"**DOI:** {doi}")
    pmid = article.get("pmid")
    if pmid:
        metadata_lines.append(f"**PMID:** {pmid}")
    pmcid = article.get("pmcid")
    if pmcid:
        metadata_lines.append(f"**PMCID:** {pmcid}")
    url = article.get("url")
    if url:
        metadata_lines.append(f"[View on PubMed]({url})")
    if metadata_lines:
        assembled.append("\n".join(metadata_lines))
    abstract = (article.get("abstract") or "").strip()
    if abstract:
        assembled.append(f"## Abstract\n{abstract}")
    introduction = (article.get("introduction") or "").strip()
    if introduction:
        assembled.append(f"## Introduction\n{introduction}")
    categories = article.get("categories") or []
    if categories:
        formatted_categories = ", ".join(str(cat) for cat in categories if cat)
        if formatted_categories:
            assembled.append(f"**Categories:** {formatted_categories}")
    if not assembled:
        return "# PubMed Article\n\nNo content available."
    return "\n\n".join(block for block in assembled if block)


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
        if not pmid.upper().startswith('PMID'):
            pmid = f'PMID{pmid}'
        return normalize_standard_document_id('pubmed', pmid), None

    raise ValueError(f'Unable to normalize PubMed markdown id: {identifier}')


def _pubmed_standard_markdown_id_from_pmcid(pmcid: str) -> str:
    normalized = str(pmcid).strip()
    if not normalized.upper().startswith('PMC'):
        normalized = f'PMC{normalized}'
    return normalize_standard_document_id('pubmed', normalized)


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
    identifier: str, force_fetch: bool = False, fast: bool = False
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
            if force_fetch:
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
                    if force_fetch:
                        return None, markdown
                    return cached_url, None
            except Exception as e:
                print(f"PubMed MD => Error converting XML: {e}")

    return None, None


class QueryConfigurationPubMed(BaseModel):
    refine_query: bool = True
    rerank: bool = True
    title_bm25_weight: float = TITLE_BM25_WEIGHT
    abstract_bm25_weight: float = ABSTRACT_BM25_WEIGHT
    abstract_vector_weight: float = ABSTRACT_VECTOR_WEIGHT
    introduction_bm25_weight: float = INTRODUCTION_BM25_WEIGHT
    introduction_vector_weight: float = INTRODUCTION_VECTOR_WEIGHT
    date_weight: float = DATE_WEIGHT
    categories: Optional[list[str]] = None
    journal: Optional[list[str]] = None
    date_range_start: int = DEFAULT_DATE_RANGE_START
    date_range_end: int = DEFAULT_DATE_RANGE_END
    refresh: bool = False
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "refine_query": True,
                "rerank": True,
                "title_bm25_weight": TITLE_BM25_WEIGHT,
                "abstract_bm25_weight": ABSTRACT_BM25_WEIGHT,
                "abstract_vector_weight": ABSTRACT_VECTOR_WEIGHT,
                "introduction_bm25_weight": INTRODUCTION_BM25_WEIGHT,
                "introduction_vector_weight": INTRODUCTION_VECTOR_WEIGHT,
                "date_weight": DATE_WEIGHT,
                "categories": ["Diabetes", "Metabolism"],
                "journal": ["The Lancet"],
                "date_range_start": 20190101,
                "date_range_end": 20241231,
                "refresh": False,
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


def get_sorting_meta(ids: list) -> tuple:
    normalized_ids: list[int] = []
    for raw in ids:
        value = _to_optional_int(raw)
        if value is not None:
            normalized_ids.append(value)
            continue
        try:
            normalized_ids.append(
                int(normalize_identifier(PUBMED, 'pmcid', raw))
            )
        except (TypeError, ValueError):
            continue
    if not normalized_ids:
        return "", ()
    sql = f"""SELECT pmcid AS id,
        publish_date,
        {publish_date_year_sql('publish_date')} AS pub_date_year,
        (publish_date / 100)::integer AS pub_date_year_month,
        publish_date AS pub_date_yyyymmdd
        FROM {PUBMED_ARTICLE_TABLE}
        WHERE pmcid = ANY(%s::bigint[])"""
    return sql, (normalized_ids,)


async def query_pubmed(topic, max_results=DEFAULT_RESULTS, config=QueryConfigurationPubMed(), agent_request=False, debug: bool = False):
    print("QUERY PUBMED: Input ================================================")
    print(topic, max_results, config)
    max_results = min(max_results, MAX_RESULTS)
    if agent_request:
        print("🤖  Call from agent request.")
        config.rerank = False
        max_results = int(max_results * RERANK_FACTOR)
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
        "query": topic,
        "config": config.model_dump(),
    }
    del query_cache_key["config"]["refresh"]
    if config.refresh:
        print(f"🔍 Skipping query cache: {query_cache_key}")
    else:
        cached_result = await query_cache_async(query_cache_key, pack_pubmed_meta)
        if cached_result:
            return cached_result
    raw_results = []
    tp_resp = None
    if isinstance(topic, dict) and ("sentences" in topic or "keywords" in topic):
        tp_resp = {
            "sentences": topic.get("sentences", []),
            "keywords": topic.get("keywords", []),
        }
    if not isinstance(topic, str):
        topic = json.dumps(topic).replace('"', ' ').replace(
            '{', ' ').replace('}', ' ').strip()
    if not tp_resp:
        tp_resp = {"sentences": [topic], "keywords": [topic]}
        if config.refine_query:
            print("> Refining query...")
            try:
                refined_resp = await refine_query(topic)
                assert isinstance(
                    refined_resp, dict) and "sentences" in refined_resp and "keywords" in refined_resp
                tp_resp = refined_resp
            except Exception as exc:
                print(f"Error refining query: {exc}")
                print("Failed to refine query, using original topic.")
    tp_resp["sentences"] = tp_resp["sentences"][:MAX_SUBQUERY_COUNT]
    tp_resp["keywords"] = tp_resp["keywords"][:MAX_SUBQUERY_COUNT]
    print("Parsed query: ", tp_resp)
    tp_resp["vector"] = (await text_encode(', '.join(tp_resp["sentences"]), query=True)) \
        if tp_resp["sentences"] else None
    if debug:
        print("[DEBUG] Parsed query payload:")
        print(json.dumps(tp_resp, indent=2))
    search_filter_args = {
        "categories": config.categories,
        "journal": config.journal,
        "date_range_start": config.date_range_start,
        "date_range_end": config.date_range_end,
        "date_range_start_precision": start_precision,
        "date_range_end_precision": end_precision,
    }
    tasks = []
    if config.title_bm25_weight > 0 and tp_resp["keywords"] or \
            (not tp_resp['keywords'] and not tp_resp['sentences']):
        if debug:
            print("[DEBUG] Scheduling title BM25 search")
        tasks.append(asyncio.create_task(_perform_bm25_search(
            tp_resp['keywords'] or [''],  # fixed topic for empty topic query
            template_bm25_search_pubmed_title,
            PUBMED_ARTICLE_TABLE, ext_args=search_filter_args)))
    if config.abstract_bm25_weight > 0 and tp_resp["keywords"]:
        if debug:
            print("[DEBUG] Scheduling abstract BM25 search")
        tasks.append(asyncio.create_task(_perform_bm25_search(
            tp_resp["keywords"], template_bm25_search_pubmed_abstract,
            PUBMED_ARTICLE_TABLE, ext_args=search_filter_args)))
    if config.introduction_bm25_weight > 0 and tp_resp["keywords"]:
        if debug:
            print("[DEBUG] Scheduling introduction BM25 search")
        tasks.append(asyncio.create_task(_perform_bm25_search(
            tp_resp["keywords"], template_bm25_search_pubmed_introduction,
            PUBMED_ARTICLE_TABLE, ext_args=search_filter_args)))
    if (
        config.abstract_vector_weight + config.introduction_vector_weight > 0
        and tp_resp["vector"]
    ):
        if debug:
            print("[DEBUG] Scheduling unified paper embedding search")
        tasks.append(asyncio.create_task(_perform_embedding_search(
            tp_resp["vector"], template_vector_search_pubmed,
            PUBMED_ARTICLE_TABLE, ext_args=search_filter_args)))
    if tasks:
        task_results = await asyncio.gather(*tasks)
        for rs in task_results:
            if debug:
                print(f"[DEBUG] Task result chunk (size={len(rs)}):")
                print(json.dumps(rs, indent=2))
            raw_results.extend(rs)
    print("> Merge RAW results...")
    merged_results = {}
    for row in raw_results:
        if debug:
            print("[DEBUG] Raw result row before merge:")
            print(json.dumps(row, indent=2))
        identifier = row["id"]
        row = {
            "title_bm25_score": 0,
            "abstract_bm25_score": 0,
            "introduction_bm25_score": 0,
            # Preserve response shape while PubMed now reads only the unified
            # paper-level vector from the main article table.
            "abstract_vector_distance": MAX_DISTANCE,
            "introduction_vector_distance": MAX_DISTANCE,
            "vector_distance": MAX_DISTANCE,
            **row,
        }
        if row.get("vector_distance") is not None:
            row["abstract_vector_distance"] = row["vector_distance"]
            row["introduction_vector_distance"] = row["vector_distance"]
        if identifier not in merged_results:
            merged_results[identifier] = row
        else:
            merged_results[identifier] = {
                **row,
                'title_bm25_score': min(MAX_SCORE, max(
                    merged_results[identifier]["title_bm25_score"],
                    row["title_bm25_score"]
                )),
                'abstract_bm25_score': min(MAX_SCORE, max(
                    merged_results[identifier]["abstract_bm25_score"],
                    row["abstract_bm25_score"]
                )),
                'introduction_bm25_score': min(MAX_SCORE, max(
                    merged_results[identifier]["introduction_bm25_score"],
                    row["introduction_bm25_score"]
                )),
                'abstract_vector_distance': min(
                    merged_results[identifier]["abstract_vector_distance"],
                    row["abstract_vector_distance"]
                ),
                'introduction_vector_distance': min(
                    merged_results[identifier]["introduction_vector_distance"],
                    row["introduction_vector_distance"]
                ),
                'vector_distance': min(
                    merged_results[identifier]["vector_distance"],
                    row["vector_distance"]
                ),
            }

    if merged_results.values():
        print("> Get sorting meta...")
        sql, values = get_sorting_meta(
            [row["id"] for row in merged_results.values()]
        )
        filtered_res = await execute_query(sql, values)
        filtered_map = {row["id"]: row for row in filtered_res}
        new_merged_results = {}
        for key in merged_results:
            if key in filtered_map:
                new_merged_results[key] = {
                    **merged_results[key], **filtered_map[key]}
        merged_results = new_merged_results

    enriched_results = merged_results.values()
    if enriched_results:
        print("> Fuse Score...")
        for row in enriched_results:
            row['date_score'] = get_pub_date_score(row.get("pub_date_year"))
            row["fusion_score"] = fusion_sort_key(
                row, title_bm25_weight=config.title_bm25_weight,
                abstract_bm25_weight=config.abstract_bm25_weight,
                introduction_bm25_weight=config.introduction_bm25_weight,
                abstract_vector_weight=config.abstract_vector_weight,
                introduction_vector_weight=config.introduction_vector_weight,
                date_weight=config.date_weight,
            )
        # Pre-sort by fusion score
        enriched_results = sorted(
            enriched_results, key=lambda x: x["fusion_score"], reverse=True)
        enriched_results = enriched_results[: min(
            MAX_RERANK_INPUT_LEN, int(max_results * RERANK_FACTOR))]
        print("> Enrich results...")
        articles_res = await get_pubmed_article_info_by_id([
            row["id"] for row in enriched_results
        ], raw=True)
        articles_map = {row["id"]: row for row in articles_res}
        for row in enriched_results:
            row.update(articles_map[row["id"]])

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
            scores = await rerank(topic, documents)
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
        print(f"{'ID':<8}   {'Vector':<8}   {'BM25':<8}   {'REF':<8}   {'Date':<8}   {'Fusion':<8}   {'Rank':<8}   {'Title':<40}   {'URL':<45}")
        print("-" * 200)
        for row in final_results:
            distance = pack_max_score(
                (
                    row.get("vector_distance"),
                    row.get("abstract_vector_distance"),
                    row.get("introduction_vector_distance"),
                )
            )
            bm25_score = pack_max_score((row.get("title_bm25_score"), row.get(
                "abstract_bm25_score"), row.get("introduction_bm25_score")))
            reference_score = pack_max_score((row.get("citation_score"),))
            date_score = pack_max_score((row.get("date_score"),))
            fusion_score = pack_max_score((row.get("fusion_score"),))
            rank_score = pack_max_score((row.get("rank_score"),))
            title = f"{row['title'][:37]}..." if len(
                row["title"]) >= 40 else row["title"]
            url = f"{row['url'][:42]}..." if len(
                row["url"]) >= 45 else row["url"]
            print(f"{row['id']:<8}   {distance:<8}   {bm25_score:<8}   {reference_score:<8}   {date_score:<8}   {fusion_score:<8}   {rank_score:<8}   {title:<40}   {url:<45}")
        # Update query cache
        await upsert_cache_async(query_cache_key, final_results, debug=debug)
    else:
        final_results = []
    return pack_resp_for_agent(final_results, pack_pubmed_meta)


async def query_pubmed_tool(
        topic_descriptions: Optional[list[str]] = None,
        topic_keywords: Optional[list[str]] = None,
        max_results: int = MAX_RESULTS,
        title_bm25_weight: float = TITLE_BM25_WEIGHT,
        abstract_bm25_weight: float = ABSTRACT_BM25_WEIGHT,
        introduction_bm25_weight: float = INTRODUCTION_BM25_WEIGHT,
        abstract_vector_weight: float = ABSTRACT_VECTOR_WEIGHT,
        introduction_vector_weight: float = INTRODUCTION_VECTOR_WEIGHT,
        date_weight: float = DATE_WEIGHT,
        categories: Optional[list[str]] = None,
        journal: Optional[list[str]] = None,
        date_range_start: int = MIN_DATE_RANGE,
        date_range_end: int = MAX_DATE_RANGE):
    """
Query PubMed articles by related `topic_descriptions` and `topic_keywords` or just filter by other conditions.

This function will use embedding vector to match the `topic_descriptions`.
This function will use BM25 to match the `topic_keywords`.

Generate a list of short `topic_descriptions` and `topic_keywords` based on user queries. These short descriptions help describe and expand the user's question and will be used as sources for embedding to assist AI models in retrieving relevant documents from the knowledge base via semantic vector RAG. The keyword list will be used for BM25 searches to find related documents in the BM25 index of the knowledge base. Only need to provide relevant outputs based on your understanding, without reviewing the topic itself, and maximize your efforts to help users with information extraction. You might need to think divergently and provide some potential keywords and phrases to enrich the content needed to answer this question as thoroughly as possible. Short descriptions and keywords are ranked by thematic relevance, with more relevant or important ones listed first. Return the most important 3 description items and 3 keywords in English. For searching specific concept topics or exclusive professional terms, keywords with a higher bm25_weight are more effective. However, for knowledge points requiring descriptive statements or semantic explanations, descriptions with a higher vector weight are more useful. You should choose, adjust, and mix search parameters based on the specific situation. When users do not have a specific search topic but possess other search conditions such as dates or journal etc., you can set both lists to empty arrays. This allows filtering articles based only on these alternative conditions.

Args:
    - topic_descriptions: List, items is string, descriptions to describe the search topic (e.g., ["heart disease", "type 2 diabetes"]), maximum is 3.
    - topic_keywords: List, items is string, keywords related to the search topic (e.g., ["heart", "diabetes"]), maximum is 3.
    - max_results: Integer, maximum number of results to return (default: 10, max: 20).
    - title_bm25_weight: Float, weight for title BM25 scoring (default: 0.2, maximum is 1, use 0 to disable this source).
    - abstract_bm25_weight: Float, weight for abstract BM25 scoring (default: 0.1, maximum is 1, use 0 to disable this source).
    - introduction_bm25_weight: Float, weight for introduction BM25 scoring (default: 0.1, maximum is 1, use 0 to disable this source).
    - abstract_vector_weight: Float, compatibility alias for unified paper vector scoring (default: 0.2, maximum is 1, use 0 to disable this contribution).
    - introduction_vector_weight: Float, compatibility alias for unified paper vector scoring (default: 0.2, maximum is 1, use 0 to disable this contribution).
    - date_weight: Float, weight for publication date scoring, latest papers have higher score (default: 0.1, maximum is 1).
    - categories: List, items is string, categories to filter, e.g. ["Diabetes"].
    - journal: List, items is string, journals to filter, e.g. ["The Lancet"] (default is `null` means no journal filter).
    - date_range_start: The start date (YYYY, YYYYMM, or YYYYMMDD) to filter the results. Missing components collapse to earliest possible day.
    - date_range_end: The end date (YYYY, YYYYMM, or YYYYMMDD) to filter the results. Missing components collapse to latest possible day.

Tip:
    - You DO NOT need to use all the index sources (title_bm25_weight, abstract_bm25_weight, introduction_bm25_weight, abstract_vector_weight, introduction_vector_weight), you can use some of them or all of them. The two vector weights are combined into a single paper-level vector score internally.
    - You DO NOT need to use all parameters and filters, you can use some of them or all of them. Try your best to help users find the most relevant articles.
    - When a user requests sorting, various `weights` can be applied to influence the sorting outcome.
    - When the user asks for the latest, newest, most recent, current, or recent articles, explicitly use `date_range_start` / `date_range_end` and raise `date_weight`. Do not rely on semantic relevance alone.
    - Reasonable defaults for recency intent: use the last 3 months for `latest` / `newest` / `most recent`, and about the last 12 months for `recent`, then widen gradually only if the first pass is too sparse.
    - For recency-focused requests, avoid letting older, highly cited articles dominate the ranking unless you clearly explain that the newer search window was too narrow.

Returns:
    List, items is dictionary, article metadata.

Example 1:
    - topic_descriptions: ["heart disease", "type 2 diabetes"]
    - topic_keywords: ["heart", "diabetes"]
    - max_results: 10,
    - title_bm25_weight: 0.2
    - abstract_bm25_weight: 0.1
    - introduction_bm25_weight: 0.1
    - abstract_vector_weight: 0.3
    - introduction_vector_weight: 0.3

Example 2:
    - topic_descriptions: []
    - topic_keywords: ["heart", "diabetes"]
    - max_results: 10,
    - title_bm25_weight: 0.8
    - abstract_bm25_weight: 0.1
    - introduction_bm25_weight: 0.1
    - journal: ["The Lancet"]
    """

    # Create config object
    config = QueryConfigurationPubMed(
        refine_query=False,
        title_bm25_weight=title_bm25_weight,
        abstract_bm25_weight=abstract_bm25_weight,
        introduction_bm25_weight=introduction_bm25_weight,
        abstract_vector_weight=abstract_vector_weight,
        introduction_vector_weight=introduction_vector_weight,
        date_weight=date_weight,
        categories=categories,
        journal=journal,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
    )
    try:
        return await query_pubmed(
            {
                "sentences": topic_descriptions if topic_descriptions else [],
                "keywords": topic_keywords if topic_keywords else [],
            },
            max_results=max_results,
            config=config,
            agent_request=True,
        )
    except Exception as exc:
        import traceback
        print(f"⚠️  Error querying PubMed: {exc}")
        print(f"Error type: {type(exc).__name__}")
        print(f"Traceback: {traceback.format_exc()}")
        return []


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

# User-agent and email for NCBI compliance (should be configured via env vars ideally, setting defaults here)
TOOL_NAME = "ii-commons-agent"
EMAIL = "agent@ii.inc"  # Replace with actual email if available in env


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
PUBMED_OAI_MIN_INTERVAL_SECONDS = 0.70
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
    normalized = value.strip()
    return normalized if normalized.isdigit() else None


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
        if count <= MAX_SMALLINT:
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
    if pmcid:
        pmcid = pmcid.split('.')[0].strip()
        if pmcid.upper().startswith('PMC'):
            pmcid = pmcid[3:]
    if not pmcid:
        pmcid = str(record.id)
    pmid = article_ids.get('pmid')
    if pmid:
        pmid = pmid.strip()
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
    doi = article_ids.get('doi')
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
        'reference_count': record.reference_count,
        'open_access': record.open_access,
        'publish_date': publish_date,
        'pub_date': record.pub_dates.get('epub') or record.pub_dates.get('ppub') or '',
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
        f"""
        INSERT INTO {PUBMED_CITATION_TABLE} (by_pmcid, pmcid, pmid, doi)
        SELECT %s, item.pmcid, item.pmid, item.doi
        FROM unnest(%s::bigint[], %s::bigint[], %s::text[])
            AS item(pmcid, pmid, doi)
        WHERE item.pmcid IS NOT NULL
           OR item.pmid IS NOT NULL
           OR item.doi IS NOT NULL
        ON CONFLICT DO NOTHING
        """,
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
    ) -> Tuple[int, int]:
        if not records:
            return 0, 0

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

            sql_journal = f"""
                INSERT INTO {PUBMED_JOURNALS_TABLE}
                    (nlm_ta, title, issn_epub, issn_ppub, publisher_id)
                VALUES (%s::citext, %s, %s, %s, %s)
                ON CONFLICT (nlm_ta) DO UPDATE SET
                    title = COALESCE(
                        NULLIF(EXCLUDED.title, ''),
                        {PUBMED_JOURNALS_TABLE}.title
                    ),
                    issn_epub = COALESCE(
                        NULLIF(EXCLUDED.issn_epub, ''),
                        {PUBMED_JOURNALS_TABLE}.issn_epub
                    ),
                    issn_ppub = COALESCE(
                        NULLIF(EXCLUDED.issn_ppub, ''),
                        {PUBMED_JOURNALS_TABLE}.issn_ppub
                    ),
                    publisher_id = COALESCE(
                        NULLIF(EXCLUDED.publisher_id, ''),
                        {PUBMED_JOURNALS_TABLE}.publisher_id
                    )
                RETURNING nlm_ta::text AS nlm_ta
            """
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
                open_access_columns = (
                    ', open_access' if open_access_observed else ''
                )
                open_access_values = ', %s' if open_access_observed else ''
                open_access_update = (
                    '                        '
                    'open_access = EXCLUDED.open_access,'
                    if open_access_observed else ''
                )

                sql_article = f"""
                    INSERT INTO {PUBMED_ARTICLE_TABLE} AS existing
                    (pmcid, pmid, doi, title, nlm_ta, journal_title, isbn,
                     dates_json, subjects, categories, abstract,
                     authors, reference_count{open_access_columns},
                     publish_date,
                     funding_statements, funders_json,
                     license_text, license_href, license_type,
                     copyright_statement, copyright_year, holder,
                     permissions_extras,
                     stored_files_json, self_uris_json, supplementary_json)
                    VALUES (%s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s{open_access_values},
                            %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (pmcid) DO UPDATE SET
                        pmid = COALESCE(EXCLUDED.pmid, existing.pmid),
                        doi = COALESCE(
                            NULLIF(EXCLUDED.doi, ''),
                            existing.doi
                        ),
                        title = COALESCE(
                            NULLIF(EXCLUDED.title, ''),
                            existing.title
                        ),
                        nlm_ta = COALESCE(EXCLUDED.nlm_ta, existing.nlm_ta),
                        journal_title = COALESCE(
                            NULLIF(EXCLUDED.journal_title, ''),
                            existing.journal_title
                        ),
                        isbn = COALESCE(
                            NULLIF(EXCLUDED.isbn, ''),
                            existing.isbn
                        ),
                        dates_json = CASE
                            WHEN EXCLUDED.dates_json IS NULL
                            THEN existing.dates_json
                            WHEN existing.dates_json IS NULL
                              OR existing.dates_json = 'null'::jsonb
                            THEN EXCLUDED.dates_json
                            WHEN jsonb_typeof(existing.dates_json) = 'object'
                              AND jsonb_typeof(EXCLUDED.dates_json) = 'object'
                            THEN existing.dates_json || EXCLUDED.dates_json
                            ELSE EXCLUDED.dates_json
                        END,
                        subjects = COALESCE(
                            EXCLUDED.subjects,
                            existing.subjects
                        ),
                        categories = CASE
                            WHEN cardinality(EXCLUDED.categories) > 0
                            THEN EXCLUDED.categories
                            ELSE existing.categories
                        END,
                        abstract = COALESCE(
                            NULLIF(EXCLUDED.abstract, ''),
                            existing.abstract
                        ),
                        authors = CASE
                            WHEN cardinality(EXCLUDED.authors) > 0
                            THEN EXCLUDED.authors
                            ELSE existing.authors
                        END,
                        reference_count = COALESCE(
                            EXCLUDED.reference_count,
                            existing.reference_count
                        ),
{open_access_update}
                        publish_date = COALESCE(
                            EXCLUDED.publish_date,
                            existing.publish_date
                        ),
                        funding_statements = CASE
                            WHEN cardinality(EXCLUDED.funding_statements) > 0
                            THEN EXCLUDED.funding_statements
                            ELSE existing.funding_statements
                        END,
                        funders_json = COALESCE(
                            EXCLUDED.funders_json,
                            existing.funders_json
                        ),
                        license_text = COALESCE(
                            NULLIF(EXCLUDED.license_text, ''),
                            existing.license_text
                        ),
                        license_href = COALESCE(
                            NULLIF(EXCLUDED.license_href, ''),
                            existing.license_href
                        ),
                        license_type = COALESCE(
                            NULLIF(EXCLUDED.license_type, ''),
                            existing.license_type
                        ),
                        copyright_statement = COALESCE(
                            NULLIF(EXCLUDED.copyright_statement, ''),
                            existing.copyright_statement
                        ),
                        copyright_year = COALESCE(
                            NULLIF(EXCLUDED.copyright_year, ''),
                            existing.copyright_year
                        ),
                        holder = COALESCE(
                            NULLIF(EXCLUDED.holder, ''),
                            existing.holder
                        ),
                        permissions_extras = CASE
                            WHEN EXCLUDED.permissions_extras IS NULL
                            THEN existing.permissions_extras
                            WHEN existing.permissions_extras IS NULL
                              OR existing.permissions_extras = 'null'::jsonb
                            THEN EXCLUDED.permissions_extras
                            WHEN jsonb_typeof(existing.permissions_extras)
                                = 'object'
                              AND jsonb_typeof(EXCLUDED.permissions_extras)
                                = 'object'
                            THEN existing.permissions_extras
                                || EXCLUDED.permissions_extras
                            ELSE EXCLUDED.permissions_extras
                        END,
                        stored_files_json = COALESCE(
                            EXCLUDED.stored_files_json,
                            existing.stored_files_json
                        ),
                        self_uris_json = COALESCE(
                            EXCLUDED.self_uris_json,
                            existing.self_uris_json
                        ),
                        supplementary_json = COALESCE(
                            EXCLUDED.supplementary_json,
                            existing.supplementary_json
                        ),
                        updated_at = CURRENT_TIMESTAMP
                """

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
        return inserted, updated + skipped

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
    asyncio.run(query_pubmed_tool(
        "type 2 diabetes", date_range_start=20150101))


__all__ = [
    "ABSTRACT_BM25_WEIGHT",
    "ABSTRACT_VECTOR_WEIGHT",
    "DATE_WEIGHT",
    "DEFAULT_DATE_RANGE_END",
    "DEFAULT_DATE_RANGE_START",
    "HARVEST_START_DATE",
    "INTRODUCTION_BM25_WEIGHT",
    "INTRODUCTION_VECTOR_WEIGHT",
    "MAX_DATE_RANGE",
    "MAX_REFERENCE_COUNT",
    "MAX_RERANK_INPUT_LEN",
    "MAX_SUBQUERY_COUNT",
    "MIN_DATE_RANGE",
    "PUBMED_ARTICLE_TABLE",
    "PUBMED_VECTOR_COLUMN",
    "QueryConfigurationPubMed",
    "SCORING_YEAR_RANGE",
    "TITLE_BM25_WEIGHT",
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
    "query_pubmed_tool",
]
