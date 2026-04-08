import asyncio
import calendar
import json
import re
import httpx
import xml.etree.ElementTree as ET

from .bm25_backend import (
    bm25_candidate_k,
    build_keyword_query,
    BM25_QUERY_FOLD_DIACRITICS,
    BM25_QUERY_LOWERCASE,
    BM25_QUERY_STEM_ENGLISH,
)
from lib.documents import jats_to_markdown
from .db import SUB_QUERY_COUNT, execute_query_async
from lib.llm import ocr_and_pack, check_markdown_cache
from datetime import date
from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, ConfigDict
from typing import Literal, Optional, Union

from .shared import (
    DEFAULT_RESULTS, MAX_AUTHORS_AND_ORGS, MAX_DISTANCE, MAX_RERANK_INPUT_LEN,
    MAX_RESULTS, MAX_SCORE, MAX_SUBQUERY_COUNT, RERANK_FACTOR,
    SCORING_YEAR_RANGE, download, get_public_base_url,
    normalize_identifier, pack_resp_for_agent, parse_identifier,
    perform_bm25_search as _perform_bm25_search,
    perform_embedding_search as _perform_embedding_search,
    query_cache_async, refine_query, rerank, text_encode,
    unaccent, upsert_cache_async,
)

# table names
PUBMED_ARTICLE_TABLE = "pubmed.ts_pubmed_articles"
PUBMED_ABSTRACT_VIEW = "pubmed.ts_pubmed_article_abstracts"
PUBMED_INTRO_VIEW = "pubmed.ts_pubmed_article_introductions"
PUBMED_CATEGORY_VIEW = "pubmed.ts_pubmed_article_categories"
PUBMED_PUBDATE_VIEW = "pubmed.ts_pubmed_article_pub_date"
PUBMED_COUNTS_TABLE = "pubmed.ts_pubmed_article_counts"
PUBMED_ABSTRACT_EMBED_TABLE = "pubmed.ts_pubmed_embed_abstract_srv"
PUBMED_SECTION_EMBED_TABLE = "pubmed.ts_pubmed_embed_body_sections_srv"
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


def template_vector_search_pubmed_abstract(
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
    sql = f"""SELECT emb.article_id AS id,
        (emb.vector <-> %s::vector) AS abstract_vector_distance
        FROM {table_name} AS emb
        JOIN {PUBMED_ARTICLE_TABLE} AS art USING (article_id)
        LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
        LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
        LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON art.journal_id = journ.journal_id
        WHERE emb.vector IS NOT NULL
        AND {filter_sql}
        ORDER BY (emb.vector <-> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = [e, *filter_values, e, 0, SUB_QUERY_COUNT]
    return sql, tuple(values)


def template_vector_search_pubmed_introduction(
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
    sql = f"""SELECT emb.article_id AS id,
        (emb.introduction_vector <-> %s::vector) AS introduction_vector_distance
        FROM {table_name} AS emb
        JOIN {PUBMED_ARTICLE_TABLE} AS art USING (article_id)
        LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
        LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
        LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON art.journal_id = journ.journal_id
        WHERE emb.introduction_vector IS NOT NULL
        AND {filter_sql}
        ORDER BY (emb.introduction_vector <-> %s::vector) ASC OFFSET %s LIMIT %s"""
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
    result = await execute_query_async(sql, ())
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
):
    title_bm25_score = result.get("title_bm25_score") or 0
    abstract_bm25_score = result.get("abstract_bm25_score") or 0
    introduction_bm25_score = result.get("introduction_bm25_score") or 0
    abstract_vector_distance = result.get("abstract_vector_distance") if result.get(
        "abstract_vector_distance") is not None else MAX_DISTANCE
    introduction_vector_distance = result.get("introduction_vector_distance") if result.get(
        "introduction_vector_distance") is not None else MAX_DISTANCE
    normalized_title_bm25_score = title_bm25_score / MAX_SCORE
    normalized_abstract_bm25_score = abstract_bm25_score / MAX_SCORE
    normalized_introduction_bm25_score = introduction_bm25_score / MAX_SCORE
    normalized_abstract_vector_distance = 1 - \
        (abstract_vector_distance / MAX_DISTANCE)
    normalized_introduction_vector_distance = 1 - \
        (introduction_vector_distance / MAX_DISTANCE)
    fusion_score = (
        title_bm25_weight * normalized_title_bm25_score
        + abstract_bm25_weight * normalized_abstract_bm25_score
        + introduction_bm25_weight * normalized_introduction_bm25_score
        + abstract_vector_weight * normalized_abstract_vector_distance
        + introduction_vector_weight * normalized_introduction_vector_distance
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
    xml_data = await download(url)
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
    res = await execute_query_async(sql, values)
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
        return await execute_query_async(sql, (int(article_id),))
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
                file_content = await download(gcs_url)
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
                pdf_bytes = await download(pdf_url)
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


def pack_max_score(values):
    numeric_values = [
        value for value in values if isinstance(value, (int, float))]
    if not numeric_values:
        return "N/A"
    return f"{max(numeric_values):.4f}"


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


def assert_id(id: str) -> str:
    id = str(id)
    if re.match(r'^[a-zA-Z0-9]+\.?[a-zA-Z0-9]+$', id) is None:
        raise ValueError(f"ID must be a valid ID: {id}")
    return id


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
    if config.abstract_vector_weight > 0 and tp_resp["vector"]:
        if debug:
            print("[DEBUG] Scheduling abstract embedding search")
        tasks.append(asyncio.create_task(_perform_embedding_search(
            tp_resp["vector"], template_vector_search_pubmed_abstract,
            PUBMED_ABSTRACT_EMBED_TABLE, ext_args=search_filter_args)))
    if config.introduction_vector_weight > 0 and tp_resp["vector"]:
        if debug:
            print("[DEBUG] Scheduling introduction embedding search")
        tasks.append(asyncio.create_task(_perform_embedding_search(
            tp_resp["vector"], template_vector_search_pubmed_introduction,
            PUBMED_SECTION_EMBED_TABLE, ext_args=search_filter_args)))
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
            "abstract_vector_distance": MAX_DISTANCE,
            "introduction_vector_distance": MAX_DISTANCE,
            **row,
        }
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
            }

    if merged_results.values():
        print("> Get sorting meta...")
        sql, values = get_sorting_meta(
            [row["id"] for row in merged_results.values()]
        )
        filtered_res = await execute_query_async(sql, values)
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
                (row.get("abstract_vector_distance"), row.get("introduction_vector_distance")))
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
    - abstract_vector_weight: Float, weight for abstract vector scoring (default: 0.2, maximum is 1, use 0 to disable this source).
    - introduction_vector_weight: Float, weight for introduction vector scoring (default: 0.2, maximum is 1, use 0 to disable this source).
    - date_weight: Float, weight for publication date scoring, latest papers have higher score (default: 0.1, maximum is 1).
    - categories: List, items is string, categories to filter, e.g. ["Diabetes"].
    - journal: List, items is string, journals to filter, e.g. ["The Lancet"] (default is `null` means no journal filter).
    - date_range_start: The start date (YYYY, YYYYMM, or YYYYMMDD) to filter the results. Missing components collapse to earliest possible day.
    - date_range_end: The end date (YYYY, YYYYMM, or YYYYMMDD) to filter the results. Missing components collapse to latest possible day.

Tip:
    - You DO NOT need to use all the index sources (title_bm25_weight, abstract_bm25_weight, introduction_bm25_weight, abstract_vector_weight, introduction_vector_weight), you can use some of them or all of them. Try your best to help users with information extraction.
    - You DO NOT need to use all parameters and filters, you can use some of them or all of them. Try your best to help users find the most relevant articles.
    - When a user requests sorting, various `weights` can be applied to influence the sorting outcome.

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
    "INTRODUCTION_BM25_WEIGHT",
    "INTRODUCTION_VECTOR_WEIGHT",
    "MAX_DATE_RANGE",
    "MAX_REFERENCE_COUNT",
    "MAX_RERANK_INPUT_LEN",
    "MAX_SUBQUERY_COUNT",
    "MIN_DATE_RANGE",
    "PUBMED_ABSTRACT_EMBED_TABLE",
    "PUBMED_ABSTRACT_VIEW",
    "PUBMED_ARTICLE_TABLE",
    "PUBMED_AUTHORS_TABLE",
    "PUBMED_BODY_SECTION_TABLE",
    "PUBMED_CATEGORY_VIEW",
    "PUBMED_INTRO_VIEW",
    "PUBMED_PUBDATE_VIEW",
    "PUBMED_SECTION_EMBED_TABLE",
    "SCORING_YEAR_RANGE",
    "TITLE_BM25_WEIGHT",
    "expand_markdown_placeholders",
    "fetch_pubmed_markdown_by_id_for_analysis",
    "fetch_pubmed_markdown_by_id_for_view",
    "get_pubmed_article_info_by_id",
    "get_pubmed_knowledge_cutoff_date",
    "get_pubmed_source_meta_by_id",
    "query_pubmed_tool",
    "query_pubmed",
    "QueryConfigurationPubMed",
]
