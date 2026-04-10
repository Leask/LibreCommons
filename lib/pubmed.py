import asyncio
import calendar
import hashlib
import json
import logging
import os
import random
import re
import tempfile
import httpx
import requests
import xml.etree.ElementTree as ET

from lib.bm25_backend import (
    bm25_candidate_k,
    build_keyword_query,
    BM25_QUERY_FOLD_DIACRITICS,
    BM25_QUERY_LOWERCASE,
    BM25_QUERY_STEM_ENGLISH,
)
from lib.env import GlobalConfig
from lib.db import SUB_QUERY_COUNT, execute, execute_query, query
from lib.jats import jats_to_markdown
from lib.ai import (
    check_markdown_cache,
    ocr_and_pack,
    refine_query,
    rerank,
    text_encode,
)
from lib.oai import BaseOAIHarvester
from lib.s3 import (
    get_address_by_key as _get_address_by_key,
    upload_file,
)
from lib.utilitas import (
    HEADERS,
    json_dumps,
)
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
# table names
PUBMED_ARTICLE_TABLE = "pubmed.ts_pubmed_articles"
PUBMED_VECTOR_COLUMN = "vector"
PUBMED_ABSTRACT_VIEW = "pubmed.ts_pubmed_article_abstracts"
PUBMED_INTRO_VIEW = "pubmed.ts_pubmed_article_introductions"
PUBMED_CATEGORY_VIEW = "pubmed.ts_pubmed_article_categories"
PUBMED_PUBDATE_VIEW = "pubmed.ts_pubmed_article_pub_date"
PUBMED_COUNTS_TABLE = "pubmed.ts_pubmed_article_counts"
PUBMED_JOURNAL_TABLE = "pubmed.ts_pubmed_journals"
PUBMED_BODY_SECTION_TABLE = "pubmed.ts_pubmed_article_body_sections"
PUBMED_AUTHORS_TABLE = "pubmed.ts_pubmed_article_authors_raw"
PUBMED_TITLE_BM25_INDEX = 'pubmed.ts_pubmed_articles_title_bm25_idx'
PUBMED_ABSTRACT_BM25_INDEX = 'pubmed.ts_pubmed_article_abstracts_bm25_idx'
PUBMED_INTRODUCTION_BM25_INDEX = (
    'pubmed.ts_pubmed_article_introductions_bm25_idx'
)

# data features
PUBMED = 'pubmed'
MAX_REFERENCE_COUNT = 200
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


def template_filter(
    categories: Optional[list[str]] = None,
    journal: Optional[list[str]] = None,
    date_range_start: int = DEFAULT_DATE_RANGE_START,
    date_range_end: int = DEFAULT_DATE_RANGE_END,
    date_range_start_precision: Optional[str] = None,
    date_range_end_precision: Optional[str] = None,
) -> tuple[str, list]:
    filters: list[str] = []
    values: list = []
    start_date = range_value_to_date(date_range_start)
    end_date = range_value_to_date(date_range_end)
    if start_date or end_date:
        if start_date and end_date and start_date > end_date:
            raise ValueError(
                "date_range_start must be less than or equal to date_range_end")
        filters.append(
            "COALESCE(md.pub_date_last_day, DATE '9999-12-31') >= %s "
            "AND COALESCE(md.pub_date_first_day, DATE '0001-01-01') <= %s"
        )
        values.extend([start_date or date.min, end_date or date.max])
        requires_day_precision = any(
            precision == "day" for precision in (date_range_start_precision, date_range_end_precision)
        )
        if requires_day_precision:
            filters.append("COALESCE(md.date_day, 0) <> 0")
    normalized_categories = normalize_categories(categories)
    if normalized_categories:
        filters.append("COALESCE(mc.categories_flat, ARRAY[]::text[]) && %s")
        values.append(normalized_categories)
    journals = assert_journal(journal)
    if journals:
        filters.append(
            "(" + " OR ".join(["COALESCE(journ.title, '') ILIKE %s" for _ in journals]) + ")")
        values.extend([f"%{name}%" for name in journals])
    filter_sql = " AND ".join(filters) if filters else "TRUE"
    return filter_sql, values


def template_fetch_pubmed_article_info(
    ids: list,
    id_type: Literal["id", "pmid", "pmcid", "doi", "hash"] = "id",
) -> tuple:
    if not ids:
        raise ValueError("ids must not be empty")
    column_map = {
        "id": ("a.article_id", "bigint"),
        "pmid": ("a.pmid", "text"),
        "pmcid": ("a.pmcid", "text"),
        "doi": ("a.doi", "text"),
        "hash": ("a.article_uuid", "uuid"),
    }
    column_name, data_type = column_map[id_type]
    normalized_ids = [normalize_identifier(PUBMED, id_type, i) for i in ids]
    sql = f"""WITH input_ids AS (
        SELECT UNNEST(%s::{data_type}[]) AS match_value
    )
    SELECT a.article_id AS id,
        a.pmid,
        a.pmcid,
        a.doi,
        a.article_uuid::text AS hash,
        a.title,
        COALESCE(ma.abstract_text, '') AS abstract,
        COALESCE(mi.introduction_text, '') AS introduction,
        COALESCE(mc.categories_flat, ARRAY[]::text[]) AS categories,
        COALESCE(md.pub_date_year, 0) AS pub_date_year,
        COALESCE(md.pub_date_year_month, 0) AS pub_date_year_month,
        COALESCE(md.pub_date_yyyymmdd, 0) AS pub_date_yyyymmdd,
        md.pub_date_first_day,
        md.pub_date_last_day,
        md.pub_date_source,
        md.date_month AS pub_date_month,
        md.date_day AS pub_date_day,
        COALESCE(cnt.ref_cnt, 0) AS citation_count,
        COALESCE(journ.title, '') AS journal,
        COALESCE(auth.authors, ARRAY[]::text[]) AS authors
        FROM {PUBMED_ARTICLE_TABLE} AS a
        JOIN input_ids AS ids ON {column_name} = ids.match_value
        LEFT JOIN {PUBMED_ABSTRACT_VIEW} AS ma USING (article_id)
        LEFT JOIN {PUBMED_INTRO_VIEW} AS mi USING (article_id)
        LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
        LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
        LEFT JOIN {PUBMED_COUNTS_TABLE} AS cnt USING (article_id)
        LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON a.journal_id = journ.journal_id
        LEFT JOIN LATERAL (
            SELECT array_remove(array_agg(NULLIF(trim(concat_ws(' ', NULLIF(author.given_raw, ''), NULLIF(author.surname_raw, ''))), '')), NULL) AS authors
            FROM {PUBMED_AUTHORS_TABLE} AS author
            WHERE author.article_id = a.article_id
        ) AS auth ON TRUE"""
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
    )
    sql = f"""SELECT art.article_id AS id,
        (art.{PUBMED_VECTOR_COLUMN} <-> %s::vector) AS vector_distance
        FROM {table_name} AS art
        LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
        LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
        LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON art.journal_id = journ.journal_id
        WHERE art.{PUBMED_VECTOR_COLUMN} IS NOT NULL
        AND {filter_sql}
        ORDER BY (art.{PUBMED_VECTOR_COLUMN} <-> %s::vector) ASC OFFSET %s LIMIT %s"""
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
    )
    if not b and filter_sql:
        sql = f"""SELECT art.article_id AS id, 0 AS title_bm25_score
            FROM {table_name} AS art
            JOIN {PUBMED_ARTICLE_TABLE} AS base USING (article_id)
            LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
            LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
            LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON base.journal_id = journ.journal_id
            WHERE {filter_sql}
            ORDER BY id DESC OFFSET %s LIMIT %s"""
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
        SELECT art.article_id AS id, bm25_hits.score AS title_bm25_score
        FROM bm25_hits
        JOIN {table_name} AS art ON art.ctid = bm25_hits.ctid
        JOIN {PUBMED_ARTICLE_TABLE} AS base USING (article_id)
        LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
        LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
        LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON base.journal_id = journ.journal_id
        WHERE {filter_sql}
        ORDER BY title_bm25_score DESC, art.article_id OFFSET %s LIMIT %s"""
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
        SELECT abs.article_id AS id,
        bm25_hits.score AS abstract_bm25_score
        FROM bm25_hits
        JOIN {table_name} AS abs ON abs.ctid = bm25_hits.ctid
        JOIN {PUBMED_ARTICLE_TABLE} AS base USING (article_id)
        LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
        LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
        LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON base.journal_id = journ.journal_id
        WHERE {filter_sql}
        ORDER BY abstract_bm25_score DESC, abs.article_id OFFSET %s LIMIT %s"""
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
        SELECT intro.article_id AS id,
        bm25_hits.score AS introduction_bm25_score
        FROM bm25_hits
        JOIN {table_name} AS intro ON intro.ctid = bm25_hits.ctid
        JOIN {PUBMED_ARTICLE_TABLE} AS base USING (article_id)
        LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
        LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
        LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON base.journal_id = journ.journal_id
        WHERE {filter_sql}
        ORDER BY introduction_bm25_score DESC, intro.article_id OFFSET %s LIMIT %s"""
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
        MAX(pub_date_last_day) AS cutoff_last_day,
        MAX(pub_date_yyyymmdd) AS cutoff_yyyymmdd,
        MAX(pub_date_year_month) AS cutoff_year_month,
        MAX(pub_date_year) AS cutoff_year
        FROM {PUBMED_PUBDATE_VIEW}"""
    result = await execute_query(sql, ())
    if not result:
        return None
    row = result[0]
    today = date.today()
    cutoff_last_day = row.get('cutoff_last_day')
    if cutoff_last_day:
        try:
            candidate = cutoff_last_day if isinstance(
                cutoff_last_day, date) else date.fromisoformat(str(cutoff_last_day))
        except Exception:
            candidate = None
        if candidate and candidate <= today:
            return candidate.isoformat()
    cutoff_yyyymmdd = row.get('cutoff_yyyymmdd')
    if cutoff_yyyymmdd:
        try:
            ymd_int = int(cutoff_yyyymmdd)
            digits = f"{ymd_int:08d}"
            candidate = date(int(digits[:4]), int(
                digits[4:6]), int(digits[6:8]))
        except Exception:
            candidate = None
        if candidate and candidate <= today:
            return candidate.isoformat()
    cutoff_year_month = row.get('cutoff_year_month')
    if cutoff_year_month:
        try:
            ym_int = int(cutoff_year_month)
            digits = f"{ym_int:06d}"
            year = int(digits[:4])
            month = int(digits[4:6])
            if month:
                day = min(28, calendar.monthrange(year, month)[1])
                candidate = date(year, month, day)
            else:
                candidate = None
        except Exception:
            candidate = None
        if candidate and candidate <= today:
            return candidate.isoformat()
    # @todo: fix the date in database!
    return '2025-07-01'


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
    id = f'pubmed:hash:{hash_value}' if hash_value else ''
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
        'reference_count': meta.get('citation_count') or 0,
        'url_ii': url_ii,
        'url_source': url_source,
        'url_markdown': url_markdown,
        'extended': {
            '_id': str(meta.get('id') or ''),
            'hash': hash_value,
            'pmid': meta.get('pmid') or '',
            'pmcid': meta.get('pmcid') or '',
        },
    }


async def get_pubmed_source_meta_by_id(identifier: str) -> Optional[dict]:
    """
    Fetch PubMed article metadata using NCBI E-utilities (efetch).
    Supports unified identifiers: pubmed:pmid:xxx, pubmed:pmcid:xxx, pubmed:doi:xxx.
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
    xml_data = await download_resource(url)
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
            'pub_date_year': pub_date_year,
            'pub_date_year_month': pub_date_year_month,
            'journal': journal,
            'citation_count': 0,
            'url': f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            'license': '',
        }

        packed_meta = pack_pubmed_meta(meta)

        # Override fields
        base_url = get_public_base_url()
        unified_id = f"{source}:{id_type}:{id_value}"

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
    if res == None and not multiple and id_type in ("pmcid", "pmid", "doi"):
        res = await get_pubmed_source_meta_by_id(f"pubmed:{id_type}:{ids[0]}")
    return res


async def fetch_pubmed_body_sections(article_id: str) -> list[dict]:
    sql = f"""SELECT title AS section_title, text AS section_text
        FROM {PUBMED_BODY_SECTION_TABLE}
        WHERE article_id = %s"""
    try:
        return await execute_query(sql, (int(article_id),))
    except (ValueError, TypeError):
        return []


def _format_author_list(authors: Optional[list[str]]) -> str:
    if not authors:
        return ""
    if len(authors) > MAX_AUTHORS_AND_ORGS:
        return ", ".join(authors[:MAX_AUTHORS_AND_ORGS]) + ", ..."
    return ", ".join(authors)


def build_pubmed_markdown(article: dict, sections: list[dict]) -> str:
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
    has_abstract_section = bool((article.get("abstract") or "").strip())
    has_introduction_section = bool(
        (article.get("introduction") or "").strip())
    body_sections: list[str] = []
    for section in sections:
        section_title = (section.get("section_title")
                         or section.get("title") or "").strip()
        section_text = (section.get("section_text")
                        or section.get("text") or "").strip()
        if not section_text:
            continue
        normalized_title = section_title.lower()
        if "abstract" in normalized_title and has_abstract_section:
            continue
        if "introduction" in normalized_title and has_introduction_section:
            continue
        if section_title:
            body_sections.append(f"## {section_title}\n{section_text}")
        else:
            body_sections.append(section_text)
    if body_sections:
        assembled.extend(body_sections)
    if not assembled:
        return "# PubMed Article\n\nNo content available."
    return "\n\n".join(block for block in assembled if block)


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
    # Check GCS cache
    try:
        gcs_url = await check_markdown_cache(meta.get('id'))
        if gcs_url:
            print(f'PubMed MD => Found in GCS cache: {gcs_url}')
            if force_fetch:
                print(f'PubMed MD => Downloading from GCS: {gcs_url}')
                file_content = await download_resource(gcs_url)
                if file_content:
                    return None, file_content.decode('utf-8') if isinstance(file_content, bytes) else file_content
            return gcs_url, None
    except Exception as e:
        print(f'⚠️ Error checking GCS cache: {e}')
    # Try to get full text
    # 1. Check for PMCID
    pmcid = meta.get('extended', {}).get('pmcid')
    pmid = meta.get('extended', {}).get('pmid')
    if not pmcid and pmid:
        # Try to resolve PMID to PMCID
        print(f"PubMed MD => Resolving PMCID for PMID: {pmid}")
        pmcid = await resolve_pmid_to_pmcid(pmid)
    if pmcid:
        print(f"PubMed MD => Found PMCID: {pmcid}")
        # 2. Try XML
        print(f"PubMed MD => Fetching XML for {pmcid}...")
        xml_content = await fetch_pmc_xml(pmcid)
        if xml_content:
            try:
                markdown = jats_to_markdown(xml_content)
                if markdown:
                    print(f"PubMed MD => Successfully converted XML to Markdown")
                    return None, markdown
            except Exception as e:
                print(f"PubMed MD => Error converting XML: {e}")
        # 3. Try PDF
        print(f"PubMed MD => XML failed/unavailable. Checking for PDF...")
        pdf_url = await fetch_pmc_pdf_url(pmcid)
        if pdf_url:
            print(f"PubMed MD => Found PDF URL: {pdf_url}")
            try:
                # Use ocr_and_pack logic
                # We need to download the PDF first
                pdf_bytes = await download_resource(pdf_url)
                if pdf_bytes:
                    try:
                        print(
                            f'PubMed MD => OCR processing PDF bytes for {pmcid}')
                        markdown, url = await ocr_and_pack(pdf_bytes, document_id=meta.get('id'))
                        if force_fetch:
                            return None, markdown
                        return url, None
                    except Exception as e:
                        print(f'⚠️ Error processing PDF bytes: {e}')
            except Exception as e:
                print(f"PubMed MD => Error processing PDF: {e}")
    # 4. Fallback to Preview
    print("PubMed MD => Generating Basic Preview on the fly...")
    article_id = meta.get('id')
    sections = await fetch_pubmed_body_sections(article_id)
    markdown = build_pubmed_markdown(meta, sections)
    return None, f"**PREVIEW ONLY**\n\n" + markdown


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
        try:
            normalized_ids.append(int(str(raw)))
        except (TypeError, ValueError):
            continue
    if not normalized_ids:
        return "", ()
    placeholders = ",".join(["%s"] * len(normalized_ids))
    sql = f"""SELECT article_id AS id,
        COALESCE(pub_date_year, 0) AS pub_date_year,
        COALESCE(pub_date_year_month, 0) AS pub_date_year_month,
        COALESCE(pub_date_yyyymmdd, 0) AS pub_date_yyyymmdd
        FROM {PUBMED_PUBDATE_VIEW}
        WHERE article_id IN ({placeholders})"""
    return sql, tuple(normalized_ids)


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
            PUBMED_ABSTRACT_VIEW, ext_args=search_filter_args)))
    if config.introduction_bm25_weight > 0 and tp_resp["keywords"]:
        if debug:
            print("[DEBUG] Scheduling introduction BM25 search")
        tasks.append(asyncio.create_task(_perform_bm25_search(
            tp_resp["keywords"], template_bm25_search_pubmed_introduction,
            PUBMED_INTRO_VIEW, ext_args=search_filter_args)))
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
            response = await client.get(ID_CONVERTER_URL, params=params, timeout=10.0)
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
            response = await client.get(url, timeout=30.0)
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
            response = await client.get(url, params=params, timeout=10.0)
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
# PubMed S3/FTP fetch helpers


PUBMED_STORAGE_BUCKET = 'medpub'
SUB_DIR_TAR = 'oa_package'


def build_pubmed_storage_address(sub_dir, rel_path):
    return _get_address_by_key(
        os.path.join(sub_dir, rel_path),
        PUBMED_STORAGE_BUCKET,
    )


# ---------------------------------------------------------------------------
# PubMed tarball fetcher


TAR_BASE_URL = 'https://ftp.ncbi.nlm.nih.gov/pub/pmc/oa_package'
DEFAULT_TAR_TIMEOUT = (5, 120)
ERR_NO_PMCID = 'No PMCID available for PubMed record.'
ERR_TAR_NOT_FOUND = 'Tarball not available for PubMed record.'


@dataclass
class TarFetchStats:
    processed: int
    downloaded: int
    skipped: int
    errors: int


class PubMedTarFetcher:
    dataset_name = 'pubmed'
    sleep_seconds = 3

    def __init__(self, *, batch_size: int = 25, request_timeout: Tuple[int, int] = DEFAULT_TAR_TIMEOUT) -> None:
        self.batch_size = batch_size
        self.request_timeout = request_timeout
        self._prepared = False
        self._operations: List[dict] = []

    async def run_cycle(self, *, sleep: bool = True) -> Optional[Dict[str, Any]]:
        await self._prepare()
        items = await self._get_unprocessed()
        probe_item = await self._ensure_probe(items)
        if not items:
            payload = {
                'dataset': self.dataset_name,
                'stats': {
                    'processed': 0,
                    'downloaded': 0,
                    'skipped': 0,
                    'errors': 0,
                },
                'operations': [],
                'active': False,
            }
            return payload

        stats = await self._process_items(items, probe_item)
        operations = self._consume_operations()
        payload = {
            'dataset': self.dataset_name,
            'stats': {
                'processed': stats.processed,
                'downloaded': stats.downloaded,
                'skipped': stats.skipped,
                'errors': stats.errors,
            },
            'operations': operations,
            'active': bool(stats.processed or stats.downloaded or operations),
        }
        if sleep:
            await asyncio.sleep(self.sleep_seconds)
        return payload

    async def run_until_idle(self) -> None:
        while True:
            result = await self.run_cycle()
            if result is None or not result.get('active'):
                break

    async def _prepare(self) -> None:
        if not self._prepared:
            self._prepared = True

    async def _get_unprocessed(self) -> List[dict]:
        sql = (
            f"SELECT article_id, pmcid FROM {PUBMED_ARTICLES_TABLE} "
            "WHERE ready = FALSE "
            "AND original_tar_storage_id IS NULL "
            "AND pmcid IS NOT NULL "
            "AND pmcid != '' "
            "ORDER BY article_id ASC LIMIT %s"
        )
        return await query(sql, (self.batch_size,))

    async def _ensure_probe(self, items: List[dict]) -> Optional[dict]:
        if not GlobalConfig.DRYRUN:
            return None
        probe = random.choice(items) if items else await self._sample_probe_item()
        if probe and probe not in items:
            items.append(probe)
        if probe:
            self._record_operation(
                'dryrun_probe',
                probe,
                {'type': 'pubmed_tar', 'pmcid': probe.get('pmcid')},
            )
            print(
                "[Dryrun] 🔍 Probing PubMed TAR download for PMCID {pmcid} (article_id {article_id})."
                .format(
                    pmcid=probe.get('pmcid'),
                    article_id=probe.get('article_id'),
                )
            )
        elif GlobalConfig.DRYRUN:
            self._record_operation(
                'dryrun_probe',
                None,
                {'type': 'pubmed_tar', 'warning': 'no_records_available'},
            )
            print(
                "[Dryrun] ⚠️ Unable to select PubMed TAR probe candidate (no records available).")
        return probe

    async def _sample_probe_item(self) -> Optional[dict]:
        sql_candidates = [
            (
                f"SELECT article_id, pmcid FROM {PUBMED_ARTICLES_TABLE} "
                "TABLESAMPLE SYSTEM (0.5) "
                "WHERE pmcid IS NOT NULL AND pmcid != '' "
                "LIMIT 1"
            ),
            (
                f"SELECT article_id, pmcid FROM {PUBMED_ARTICLES_TABLE} "
                "ORDER BY article_id DESC LIMIT 1"
            ),
        ]
        for sql in sql_candidates:
            rows = await query(sql)
            if rows:
                return rows[0]
        return None

    async def _process_items(self, items: List[dict], probe_item: Optional[dict]) -> TarFetchStats:
        processed = 0
        downloaded = 0
        skipped = 0
        errors = 0
        hash_source = json_dumps(items)
        task_hash = hashlib.sha256(
            hash_source.encode('utf-8')).hexdigest()[:16]
        with tempfile.TemporaryDirectory(suffix=f'-{task_hash}') as tmpdir:
            for record in items:
                processed += 1
                article_id = record.get('article_id')
                if not GlobalConfig.DRYRUN:
                    print(f'✨ Processing record: {article_id}')
                try:
                    await self._process_single(
                        record,
                        tmpdir,
                        dryrun_probe=GlobalConfig.DRYRUN and probe_item is not None and record is probe_item,
                    )
                    downloaded += 1
                except Exception as exc:  # pragma: no cover - defensive guard
                    message = str(exc)
                    if message in {ERR_NO_PMCID, ERR_TAR_NOT_FOUND}:
                        print(f'⚠️ Skipping {article_id}: {message}')
                        skipped += 1
                        if not GlobalConfig.DRYRUN:
                            await self._update_origin(article_id, '')
                        continue
                    print(f'❌ Error handling {article_id}: {message}')
                    errors += 1
                    if not GlobalConfig.DRYRUN:
                        await self._update_origin(article_id, '')
                    raise
        return TarFetchStats(processed, downloaded, skipped, errors)

    async def _process_single(self, record: dict, tmpdir: str, *, dryrun_probe: bool = False) -> None:
        article_id = record['article_id']
        pmcid = self._normalize_pmcid(record.get('pmcid'))
        if not pmcid:
            raise RuntimeError(ERR_NO_PMCID)
        rel_path = self._build_rel_path(pmcid)
        tar_url = self._build_tar_url(rel_path)
        s3_key = build_pubmed_storage_address(SUB_DIR_TAR, rel_path)
        if GlobalConfig.DRYRUN:
            self._record_operation(
                'update_origin_tar',
                {'article_id': article_id},
                {'pmcid': pmcid, 's3_key': s3_key,
                    'tar_url': tar_url, 'article_id': article_id},
            )
            if not dryrun_probe:
                return
            self._dryrun_download_tar(pmcid, tar_url, tmpdir)
            self._record_operation(
                'simulate_update_origin_tar',
                {'article_id': article_id},
                {
                    'table': PUBMED_ARTICLES_TABLE,
                    'pmcid': pmcid,
                    'article_id': article_id,
                    'planned_original_tar_storage_id': s3_key,
                    'sql': self._format_update_sql(article_id, s3_key),
                },
            )
            return

        local_path = os.path.join(tmpdir, f'{pmcid}.tar.gz')
        await asyncio.to_thread(self._download_tar, tar_url, local_path)
        print(f'✅ Downloaded {tar_url} => {local_path}')
        origin_storage_id = await asyncio.to_thread(
            upload_file,
            local_path,
            s3_key,
            bucket=PUBMED_STORAGE_BUCKET,
        )
        print(f'✅ Uploaded to S3: {origin_storage_id}')
        await self._update_origin(article_id, origin_storage_id)

    async def _update_origin(self, article_id: int, storage_id: str) -> None:
        await execute(
            f"UPDATE {PUBMED_ARTICLES_TABLE} "
            "SET original_tar_storage_id = %s "
            "WHERE article_id = %s",
            (storage_id or '', article_id),
        )
        if not GlobalConfig.DRYRUN:
            print(
                f"🔥 Updated record {article_id} with TAR storage {storage_id or ''}")

    @staticmethod
    def _normalize_pmcid(raw: Any) -> Optional[str]:
        if raw is None:
            return None
        text = str(raw).strip()
        if not text:
            return None
        text = text.upper()
        if text.startswith('PMCID:'):
            text = text.split(':', 1)[1].strip()
        if not text.startswith('PMC'):
            digits_only = ''.join(ch for ch in text if ch.isdigit())
            if digits_only:
                text = f'PMC{digits_only}'
            else:
                return None
        digits = ''.join(ch for ch in text if ch.isdigit())
        if not digits:
            return None
        return f'PMC{digits}'

    @staticmethod
    def _build_rel_path(pmcid: str) -> str:
        digest = hashlib.md5(pmcid.encode('utf-8')).hexdigest()
        return os.path.join(digest[:2], digest[2:4], f'{pmcid}.tar.gz')

    @staticmethod
    def _build_tar_url(rel_path: str) -> str:
        normalized = rel_path.replace(os.sep, '/')
        url = f'{TAR_BASE_URL}/{normalized}'
        print(f'🔗 TAR URL: {url}')
        return url

    def _download_tar(self, url: str, destination: str) -> None:
        try:
            response = requests.get(
                url,
                headers=HEADERS,
                stream=True,
                timeout=self.request_timeout,
            )
        except requests.RequestException as exc:
            raise RuntimeError(
                f'Network error fetching tarball: {exc}') from exc
        if response.status_code == 404:
            raise RuntimeError(ERR_TAR_NOT_FOUND)
        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            raise RuntimeError(f'HTTP error fetching tarball: {exc}') from exc
        with open(destination, 'wb') as handle:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    handle.write(chunk)

    def _record_operation(self, action: str, meta: Optional[dict], detail: Optional[dict] = None) -> None:
        if not GlobalConfig.DRYRUN:
            return
        record: Dict[str, Any] = {'action': action}
        if meta:
            if meta.get('article_id') is not None:
                record['article_id'] = str(meta['article_id'])
            elif meta.get('id') is not None:
                record['id'] = str(meta['id'])
        if detail is not None:
            record['detail'] = detail
        self._operations.append(record)

    def _consume_operations(self) -> List[dict]:
        if not self._operations:
            return []
        ops = list(self._operations)
        self._operations.clear()
        return ops

    def _dryrun_download_tar(self, pmcid: str, tar_url: str, tmpdir: str) -> None:
        local_path = os.path.join(tmpdir, f'dryrun-{pmcid}.tar.gz')
        print(
            "[Dryrun] ⬇️ Attempting PubMed TAR download for {pmcid} from {url}."
            .format(pmcid=pmcid, url=tar_url)
        )
        try:
            self._download_tar(tar_url, local_path)
            print(f'[Dryrun] ✅ Downloaded TAR: {tar_url}')
        finally:
            try:
                os.remove(local_path)
            except OSError:
                pass

    @staticmethod
    def _format_update_sql(article_id: int, s3_key: str) -> str:
        return (
            f"UPDATE {PUBMED_ARTICLES_TABLE} SET original_tar_storage_id = '{s3_key}' "
            f"WHERE article_id = {article_id};"
        )

# ---------------------------------------------------------------------------
# PubMed OAI harvesting


PUBMED_DATASET = 'pubmed'
PUBMED_PROGRESS_TABLE = 'ts_pubmed_oai_progress'
OAI_ENDPOINT = 'https://pmc.ncbi.nlm.nih.gov/api/oai/v1/mh/'
METADATA_PREFIX = 'pmc_fm'
HARVEST_START_DATE = date(2025, 1, 1)
REQUEST_TIMEOUT = (10, 60)
SLEEP_SECONDS = 10
PUBMED_ARTICLES_TABLE = 'pubmed.ts_pubmed_articles'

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
    authors_raw: List[dict] = field(default_factory=list)
    categories: List[str] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)
    journal_meta: Dict[str, Any] = field(default_factory=dict)
    pub_dates: Dict[str, str] = field(default_factory=dict)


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
        meta['nlm_ta'] = nlm_ta

    meta['title'] = _extract_text(jm.find('j:journal-title-group/j:journal-title', ns))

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


def _collect_counts(article_meta: ET.Element, ns: Dict[str, str]) -> Dict[str, int]:
    counts = {}
    counts_node = article_meta.find('j:counts', ns)
    if counts_node is not None:
        mapping = {
            'j:page-count': 'page_cnt',
            'j:fig-count': 'fig_cnt',
            'j:table-count': 'table_cnt',
            'j:equation-count': 'eq_cnt',
            'j:ref-count': 'ref_cnt'
        }
        for tag, key in mapping.items():
            node = counts_node.find(tag, ns)
            if node is not None:
                val = node.get('count')
                if val and val.isdigit():
                    counts[key] = int(val)
    return counts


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


def _collect_raw_authors(article_meta: ET.Element, ns: Dict[str, str]) -> List[dict]:
    authors: List[dict] = []

    # 1. Collect potential emails from author-notes/corresp if not in contrib
    # This is a bit heuristic, but common in PMC
    corresp_emails: Dict[str, str] = {}
    author_notes = article_meta.find('j:author-notes', ns)
    if author_notes is not None:
        for corresp in author_notes.findall('j:corresp', ns):
            # identifier might be id or via label?
            # heuristic: just collect all emails found in corresp?
            # Or map by id if possible.
            # Many times corresp="yes" in contrib tags it, but link is weak.
            # For now, let's rely on contrib-based extraction + check global corresp map if needed?
            # Actually, simplest is to extract what's strictly associated.
            pass

    index = 0
    for contrib in article_meta.findall('j:contrib-group/j:contrib', ns):
        contrib_type = contrib.get('contrib-type')
        if contrib_type and contrib_type != 'author':
            continue

        index += 1

        # Name
        name_node = contrib.find('j:name', ns)
        surname = _extract_text(
            name_node.find('j:surname', ns)) if name_node is not None else ''
        given = _extract_text(
            name_node.find('j:given-names', ns)) if name_node is not None else ''

        # Fallback to string-name if structured name is missing
        if not surname and not given:
            string_name = _extract_text(contrib.find('j:string-name', ns))
            if string_name:
                surname = string_name # Put full name in surname? or split?
                # User schema has surname_raw / given_raw.
                # Let's just create a raw_json entry for string_name and leave fields empty or best effort.
                pass

        # Affiliations
        aff_ids = [xref.get('rid') for xref in contrib.findall(
            'j:xref[@ref-type=\"aff\"]', ns) if xref.get('rid')]
        # Unique and sorted
        aff_ids = sorted(list(set(aff_ids)))

        # ORCID
        orcid = ''
        for cid in contrib.findall('j:contrib-id', ns):
            if cid.get('contrib-id-type') == 'orcid':
                orcid = _extract_text(cid)
                break

        # Emails
        emails: List[str] = []
        for email_node in contrib.findall('j:email', ns):
            em = _extract_text(email_node)
            if em:
                emails.append(em)

        # Corresponding
        is_corresponding = contrib.get('corresp') == 'yes'

        # Equal contrib
        equal_contrib = False
        # Check explicit role
        for role in contrib.findall('j:role', ns):
            if role.get('equal-contrib') == 'yes':
                equal_contrib = True
                break

        # Addresses / URI
        uri = _extract_text(contrib.find('j:uri', ns))
        if not uri:
            uri_node = contrib.find('j:address/j:uri', ns)
            if uri_node is not None:
                uri = _extract_text(uri_node)

        # Degrees
        degrees: List[str] = []
        for deg in contrib.findall('j:degrees', ns):
            d = _extract_text(deg)
            if d:
                degrees.append(d)

        raw_json = {
            'surname': surname,
            'given-names': given,
            'aff_ids': aff_ids,
            'orcid': orcid,
            'emails': emails,
            'corresp': is_corresponding,
            'equal_contrib': equal_contrib,
            'degrees': degrees,
            'uri': uri
        }

        authors.append({
            'author_idx': index,
            'surname_raw': surname,
            'given_raw': given,
            'email_raw': emails[0] if emails else None,
            'phones_raw': [],
            'equal_contrib': equal_contrib,
            'aff_ids_raw': aff_ids,
            'raw_json': raw_json,
            # 'trans_surname_raw': None,
            # 'trans_given_raw': None,
            # 'trans_lang': None,
            'degrees': degrees,
            'orcid': orcid,
            'uri': uri,
            'corresponding': is_corresponding
        })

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
        conditions.append('pmcid = ANY(%s)')
        params.append(pmc_ids)
    if pm_ids:
        conditions.append('pmid = ANY(%s)')
        params.append(pm_ids)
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


def build_subjects_json(record: PubMedRecord) -> Optional[Dict[str, list]]:
    subjects: Dict[str, list] = {}
    if record.sections:
        subjects['sections'] = record.sections
    if record.mesh_headings:
        subjects['mesh_headings'] = record.mesh_headings
    if record.publication_types:
        subjects['publication_types'] = record.publication_types
    if record.chemicals:
        subjects['chemicals'] = record.chemicals
    if record.categories:
        subjects['heading'] = record.categories
    return subjects or None


def build_keywords(record: PubMedRecord) -> Optional[List[str]]:
    keywords: List[str] = []
    for group in record.keywords:
        keywords.extend(group.get('keywords', []))
    return keywords or None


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
    keywords = build_keywords(record)
    if record.chemicals:
        for chem in record.chemicals:
            if chem.get('Name'):
                keywords.append(chem['Name'])

    dates_json = build_dates_json(record)
    subjects_json = build_subjects_json(record)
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
    return {
        'pmid': pmid,
        'pmcid': pmcid,
        'doi': doi,
        'publisher_id_raw': publisher_id_raw,
        'article_type_raw': article_type_raw,
        'title': record.title,
        'journal': record.journal,
        'abstract': record.abstract,
        'pub_date': record.pub_dates.get('epub') or record.pub_dates.get('ppub') or '',
        'pub_year': record.pub_date_year,
        'dates_json': dates_json,
        'language': record.language,
        'country': record.country,
        'isbn': record.isbn,
        'pub_type': record.publication_types,
        'subjects_json': subjects_json,
        'keywords': keywords,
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
        'authors_json': record.authors,
        'article_authors': record.authors_raw,
        'mesh_headings': record.mesh_headings,
        'chemicals': record.chemicals,
        'article_ids_json': record.article_ids,
        'history_json': record.history,
        'funding_map': record.funding,
        'permissions_json': record.permissions,
        'raw_record_xml': '',  # Placeholder as raw XML is not currently in PubMedRecord
    }


async def insert_pubmed_article(payload: Dict[str, Any]) -> None:
    columns = [
        'pmid',
        'pmcid',
        'doi',
        'publisher_id_raw',
        'article_type_raw',
        'title',
        'dates_json',
        'subjects_json',
        'keywords',
        'funding_statements',
        'funders_json',
        'license_text',
        'license_href',
        'license_type',
        'copyright_statement',
        'copyright_year',
        'holder',
        'permissions_extras',
        'supplementary_json',
        'stored_files_json',
        'self_uris_json',
        'processing_status',
        'ready',
    ]
    placeholders = ', '.join(['%s'] * len(columns))
    values = [
        payload.get('pmid'),
        payload.get('pmcid'),
        payload.get('doi'),
        payload.get('publisher_id_raw'),
        payload.get('article_type_raw'),
        payload.get('title'),
        Jsonb(payload.get('dates_json')) if payload.get(
            'dates_json') else None,
        Jsonb(payload.get('subjects_json')) if payload.get(
            'subjects_json') else None,
        payload.get('keywords'),
        payload.get('funding_statements'),
        Jsonb(payload.get('funders_json')) if payload.get(
            'funders_json') else None,
        payload.get('license_text'),
        payload.get('license_href'),
        payload.get('license_type'),
        payload.get('copyright_statement'),
        payload.get('copyright_year'),
        payload.get('holder'),
        Jsonb(payload.get('permissions_extras')) if payload.get(
            'permissions_extras') else None,
        Jsonb(payload.get('supplementary_json')) if payload.get(
            'supplementary_json') else Jsonb([]),
        Jsonb(payload.get('stored_files_json')) if payload.get(
            'stored_files_json') else Jsonb([]),
        Jsonb(payload.get('self_uris_json')) if payload.get(
            'self_uris_json') else Jsonb([]),
        'harvested',
        False,
    ]
    sql = f"INSERT INTO {PUBMED_ARTICLES_TABLE} ({', '.join(columns)}) VALUES ({placeholders})"
    await execute(sql, tuple(values))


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


def _get_best_pub_date(pub_dates: Dict[str, str]) -> Optional[dict]:
    if not pub_dates:
        return None

    # Priority: pub, epub, others
    priority = {'pub': 1, 'epub': 2}

    candidates = []
    for dtype, dstr in pub_dates.items():
        if not dstr:
            continue
        prio = priority.get(dtype, 3)
        candidates.append((prio, dtype, dstr))

    if not candidates:
        return None

    candidates.sort(key=lambda x: x[0])
    best = candidates[0]
    dtype, dstr = best[1], best[2]

    # Parse YYYY-MM-DD
    parts = dstr.split('-')
    year, month, day = 0, 0, 0
    if len(parts) >= 1 and parts[0].isdigit():
        year = int(parts[0])
    if len(parts) >= 2 and parts[1].isdigit():
        month = int(parts[1])
    if len(parts) >= 3 and parts[2].isdigit():
        day = int(parts[2])

    # Calculate derived fields
    yyyymmdd = 0
    year_month = 0
    first_day = None
    last_day = None

    if year > 0:
        if month > 0:
             year_month = year * 100 + month
             if day > 0:
                 yyyymmdd = year_month * 100 + day
                 try:
                    first_day = date(year, month, day)
                    last_day = first_day
                 except ValueError:
                    pass
             else:
                 # Month precision
                 try:
                    first_day = date(year, month, 1)
                    last_day = date(year, month, calendar.monthrange(year, month)[1])
                 except ValueError:
                    pass
        else:
            # Year precision
            try:
                first_day = date(year, 1, 1)
                last_day = date(year, 12, 31)
            except ValueError:
                pass

    return {
        'pub_date_source': dtype,
        'pub_date_year': year,
        'pub_date_year_month': year_month,
        'pub_date_yyyymmdd': yyyymmdd,
        'pub_date_first_day': first_day,
        'pub_date_last_day': last_day,
        'date_month': month,
        'date_day': day
    }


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


class PubMedOAIHarvester(BaseOAIHarvester[PubMedRecord]):
    def __init__(self) -> None:
        super().__init__(
            dataset_name=PUBMED_DATASET,
            progress_table=PUBMED_PROGRESS_TABLE,
            oai_endpoint=OAI_ENDPOINT,
            harvest_start_date=HARVEST_START_DATE,
            metadata_prefix=METADATA_PREFIX,
            request_timeout=REQUEST_TIMEOUT,
            sleep_seconds=SLEEP_SECONDS,
            logger=logger,
            debug_prefix='PubMedOAI',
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
            authors_raw = _collect_raw_authors(article_meta, ns)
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
            counts = _collect_counts(article_meta, ns)
            journal_meta = _collect_journal_meta(front, ns)
            pub_dates_map = _collect_pub_date(article_meta, ns)
            body = article.find('j:body', ns)
            sections = _collect_sections(body, ns)
            processing_meta = _collect_processing_meta(
                article.find('j:processing-meta', ns))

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
                authors_raw=authors_raw,
                categories=categories,
                counts=counts,
                journal_meta=journal_meta,
                pub_dates=pub_dates_map,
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

        # Identify unique journals in this batch
        unique_journals = {}
        for record in records:
            if record.journal_meta:
                 key = record.journal_meta.get('nlm_ta') or record.journal_meta.get('title')
                 if key:
                     unique_journals[key] = record.journal_meta

        # Resolve Journal IDs
        journal_id_map = {}
        for key, meta in unique_journals.items():
            nlm_ta = meta.get('nlm_ta')
            if not nlm_ta:
                continue

            rows = await query(
                'SELECT journal_id FROM pubmed.ts_pubmed_journals '
                'WHERE nlm_ta = %s',
                (nlm_ta,),
            )
            row = rows[0] if rows else None
            if row:
                journal_id_map[nlm_ta] = row['journal_id']
            else:
                sql_journal = """
                INSERT INTO pubmed.ts_pubmed_journals (nlm_ta, title, issn_epub, issn_ppub, publisher_id)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (nlm_ta) DO UPDATE SET
                    title = EXCLUDED.title,
                    issn_epub = EXCLUDED.issn_epub,
                    issn_ppub = EXCLUDED.issn_ppub,
                    publisher_id = EXCLUDED.publisher_id
                RETURNING journal_id
                """
                try:
                    res = await query(sql_journal, (
                        nlm_ta,
                        meta.get('title'),
                        meta.get('issn_epub'),
                        meta.get('issn_ppub'),
                        meta.get('publisher_id')
                    ))
                    row = res[0] if res else None
                    if row:
                        journal_id_map[nlm_ta] = row['journal_id']
                except Exception as e:
                    logger.warning(f"Failed to upsert journal {nlm_ta}: {e}")

        inserted = 0
        skipped = 0
        for (pmcid, pmid), record in zip(extracted, records):
            if pmcid in existing_pmcids or (pmid and pmid in existing_pmids):
                skipped += 1
                if GlobalConfig.DRYRUN and operations is not None:
                    entry = {'action': 'skip_existing', 'pmcid': pmcid}
                    if pmid:
                        entry['pmid'] = pmid
                    operations.append(entry)
                continue

            try:
                payload = build_article_payload(record)

                journal_id = None
                if record.journal_meta:
                    nta = record.journal_meta.get('nlm_ta')
                    if nta:
                        journal_id = journal_id_map.get(nta)

                if GlobalConfig.DRYRUN:
                    print('[Dryrun] Would insert article', pmcid)
                    if operations is not None:
                        operations.append(
                            {
                                'action': 'insert_ts_pubmed',
                                'payload': payload,
                            }
                        )
                    existing_pmcids.add(pmcid)
                    if pmid:
                        existing_pmids.add(pmid)
                    inserted += 1
                    continue

                sql_article = """
                INSERT INTO pubmed.ts_pubmed_articles
                (pmcid, pmid, title, journal_id, isbn,
                 dates_json, subjects_json, keywords,
                 funding_statements, funders_json,
                 license_text, license_href, license_type,
                 copyright_statement, copyright_year, holder,
                 permissions_extras,
                 stored_files_json, self_uris_json, supplementary_json)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (article_id) DO NOTHING
                RETURNING article_id
                """

                res = await query(sql_article, (
                    payload['pmcid'],
                    payload['pmid'],
                    payload['title'],
                    payload['journal_id'] if 'journal_id' in payload else journal_id,
                    payload['isbn'],
                    Jsonb(payload['dates_json']),
                    Jsonb(payload['subjects_json']),
                    payload['keywords'],
                    payload['funding_statements'],
                    Jsonb(payload['funders_json']),
                    payload['license_text'],
                    payload['license_href'],
                    payload['license_type'],
                    payload['copyright_statement'],
                    payload['copyright_year'],
                    payload['holder'],
                    Jsonb(payload['permissions_extras']),
                    Jsonb(payload['stored_files_json']),
                    Jsonb(payload['self_uris_json']),
                    Jsonb(payload['supplementary_json'])
                ))

                article_id = None
                row = res[0] if res else None
                if row:
                    article_id = row['article_id']
                else:
                    chk = await query(
                        'SELECT article_id FROM pubmed.ts_pubmed_articles '
                        'WHERE pmcid = %s',
                        (pmcid,),
                    )
                    row = chk[0] if chk else None
                    if row:
                        article_id = row['article_id']

                if not article_id:
                    logger.warning(f"Could not resolve article_id for {pmcid}")
                    continue

                if record.authors_raw:
                    author_values = []
                    for auth in record.authors_raw:
                        author_values.append((
                            article_id,
                            auth['author_idx'],
                            auth['surname_raw'],
                            auth['given_raw'],
                            auth['email_raw'],
                            auth['phones_raw'],
                            auth['equal_contrib'],
                            auth['aff_ids_raw'],
                            Jsonb(auth['raw_json']),
                            auth['degrees'],
                            auth['orcid'],
                            auth['uri'],
                            auth['corresponding']
                        ))
                    if author_values:
                        sql_auth = """
                        INSERT INTO pubmed.ts_pubmed_article_authors_raw
                        (article_id, author_idx, surname_raw, given_raw, email_raw, phones_raw, equal_contrib, aff_ids_raw, raw_json, degrees, orcid, uri, corresponding)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (article_id, author_idx) DO UPDATE SET
                        surname_raw = EXCLUDED.surname_raw,
                        given_raw = EXCLUDED.given_raw,
                        email_raw = EXCLUDED.email_raw,
                        phones_raw = EXCLUDED.phones_raw,
                        equal_contrib = EXCLUDED.equal_contrib,
                        aff_ids_raw = EXCLUDED.aff_ids_raw,
                        raw_json = EXCLUDED.raw_json,
                        degrees = EXCLUDED.degrees,
                        orcid = EXCLUDED.orcid,
                        uri = EXCLUDED.uri,
                        corresponding = EXCLUDED.corresponding;
                        """
                        await execute(sql_auth, author_values, batch=True)

                if record.abstract:
                    sql_abs_sec = """
                    INSERT INTO pubmed.ts_pubmed_article_abstract_sections (article_id, order_no, text, lang)
                    VALUES (%s, 1, %s, 'en')
                    ON CONFLICT (article_id, lang, order_no) DO UPDATE SET
                        text = EXCLUDED.text
                    """
                    await execute(sql_abs_sec, (article_id, record.abstract))

                    # [NEW] ts_pubmed_article_abstracts
                    await execute("""
                    INSERT INTO pubmed.ts_pubmed_article_abstracts (article_id, abstract_text)
                    VALUES (%s, %s)
                    ON CONFLICT (article_id) DO UPDATE SET abstract_text = EXCLUDED.abstract_text
                    """, (article_id, record.abstract))

                # [NEW] ts_pubmed_article_categories
                all_cats = set(record.categories or [])
                if record.mesh_headings:
                    for mesh in record.mesh_headings:
                        if 'descriptor_name' in mesh:
                            all_cats.add(mesh['descriptor_name'])
                        if 'qualifier_name' in mesh:
                            all_cats.add(mesh['qualifier_name'])
                if record.keywords:
                    for grp in record.keywords:
                            for kw in grp.get('keywords', []):
                                all_cats.add(kw)
                if all_cats:
                    await execute("""
                    INSERT INTO pubmed.ts_pubmed_article_categories (article_id, categories_flat)
                    VALUES (%s, %s)
                    ON CONFLICT (article_id) DO UPDATE SET categories_flat = EXCLUDED.categories_flat
                    """, (article_id, list(all_cats)))

                # [NEW] ts_pubmed_article_pub_date
                best_date = _get_best_pub_date(record.pub_dates)
                if best_date:
                    await execute("""
                    INSERT INTO pubmed.ts_pubmed_article_pub_date
                    (article_id, pub_date_source, pub_date_year, pub_date_year_month, pub_date_yyyymmdd,
                        pub_date_first_day, pub_date_last_day, date_month, date_day)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (article_id) DO UPDATE SET
                        pub_date_source = EXCLUDED.pub_date_source,
                        pub_date_year = EXCLUDED.pub_date_year,
                        pub_date_year_month = EXCLUDED.pub_date_year_month,
                        pub_date_yyyymmdd = EXCLUDED.pub_date_yyyymmdd,
                        pub_date_first_day = EXCLUDED.pub_date_first_day,
                        pub_date_last_day = EXCLUDED.pub_date_last_day,
                        date_month = EXCLUDED.date_month,
                        date_day = EXCLUDED.date_day
                    """, (
                        article_id,
                        best_date['pub_date_source'],
                        best_date['pub_date_year'],
                        best_date['pub_date_year_month'],
                        best_date['pub_date_yyyymmdd'],
                        best_date['pub_date_first_day'],
                        best_date['pub_date_last_day'],
                        best_date['date_month'],
                        best_date['date_day']
                    ))

                if record.counts:
                    sql_counts = """
                    INSERT INTO pubmed.ts_pubmed_article_counts
                    (article_id, page_cnt, fig_cnt, table_cnt, ref_cnt, eq_cnt)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (article_id) DO UPDATE SET
                        page_cnt = EXCLUDED.page_cnt,
                        fig_cnt = EXCLUDED.fig_cnt,
                        table_cnt = EXCLUDED.table_cnt,
                        ref_cnt = EXCLUDED.ref_cnt,
                        eq_cnt = EXCLUDED.eq_cnt
                    """
                    await execute(sql_counts, (
                        article_id,
                        record.counts.get('page_cnt'),
                        record.counts.get('fig_cnt'),
                        record.counts.get('table_cnt'),
                        record.counts.get('ref_cnt'),
                        record.counts.get('eq_cnt')
                    ))

                if record.mesh_headings:
                    # Ensure table exists
                    await execute("""
                    CREATE TABLE IF NOT EXISTS pubmed.ts_pubmed_mesh_headings (
                        id BIGSERIAL PRIMARY KEY,
                        article_id BIGINT NOT NULL,
                        DescriptorName VARCHAR NOT NULL,
                        DescriptorUI VARCHAR NOT NULL,
                        DescriptorMajor BOOLEAN NOT NULL,
                        QualifierName VARCHAR DEFAULT NULL,
                        QualifierUI VARCHAR DEFAULT NULL,
                        QualifierMajor BOOLEAN DEFAULT NULL,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE INDEX IF NOT EXISTS ts_pubmed_mesh_headings_article_id_index ON pubmed.ts_pubmed_mesh_headings (article_id);
                    CREATE UNIQUE INDEX IF NOT EXISTS ts_pubmed_mesh_headings_unique ON pubmed.ts_pubmed_mesh_headings
                        (article_id, DescriptorName, DescriptorUI, DescriptorMajor, QualifierName, QualifierUI, QualifierMajor);
                    """)

                    mesh_values = []
                    for desc in record.mesh_headings:
                        qualifiers = desc.get('Qualifiers', [])
                        if not qualifiers:
                            qualifiers = [{'QualifierName': None, 'QualifierUI': None, 'MajorTopicYN': None}]

                        d_major = True if desc.get('MajorTopicYN') == 'Y' else False

                        for qual in qualifiers:
                            q_major = None
                            if qual.get('MajorTopicYN') is not None:
                                q_major = True if qual.get('MajorTopicYN') == 'Y' else False

                            mesh_values.append((
                                article_id,
                                desc['DescriptorName'],
                                desc['DescriptorUI'],
                                d_major,
                                qual.get('QualifierName'),
                                qual.get('QualifierUI'),
                                q_major
                            ))

                    if mesh_values:
                        sql_mesh = """
                        INSERT INTO pubmed.ts_pubmed_mesh_headings
                        (article_id, DescriptorName, DescriptorUI, DescriptorMajor, QualifierName, QualifierUI, QualifierMajor)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (article_id, DescriptorName, DescriptorUI, DescriptorMajor, QualifierName, QualifierUI, QualifierMajor) DO NOTHING
                        """
                        await execute(sql_mesh, mesh_values, batch=True)

                existing_pmcids.add(pmcid)
                if pmid:
                    existing_pmids.add(pmid)
                inserted += 1
            except Exception as exc:
                skipped += 1
                logger.warning('Skipping PubMed %s due to %s', record.id, exc)
        return inserted, skipped

    def serialize_record(self, record: PubMedRecord) -> dict:
        return asdict(record)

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
    "PUBMED_ABSTRACT_VIEW",
    "PUBMED_ARTICLE_TABLE",
    "PUBMED_AUTHORS_TABLE",
    "PUBMED_BODY_SECTION_TABLE",
    "PUBMED_CATEGORY_VIEW",
    "PUBMED_INTRO_VIEW",
    "PUBMED_PUBDATE_VIEW",
    "PUBMED_VECTOR_COLUMN",
    "QueryConfigurationPubMed",
    "SCORING_YEAR_RANGE",
    "TITLE_BM25_WEIGHT",
    "PubMedOAIHarvester",
    "PubMedRecord",
    "PubMedTarFetcher",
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
