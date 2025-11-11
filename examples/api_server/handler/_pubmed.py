import aiohttp
import asyncio
import calendar
import concurrent.futures
import json
import os
from datetime import date, datetime
from typing import Literal, Optional, Union
from uuid import UUID, uuid4
import re

from .shared import (
    MAX_DISTANCE, MAX_SCORE, MAX_AUTHORS_AND_ORGS, parse_request, unaccent
)

from .agent import register_tool, send, send_sync
from .db import SUB_QUERY_COUNT, escape_bm25_query_simple, execute_query
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.types import (
    Message,
    Part,
    Role,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
    TextPart,
)
from a2a.utils.message import new_agent_parts_message
from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, ConfigDict

from .handler import (
    refine_query,
    perform_embedding_search as _perform_embedding_search,
    perform_bm25_search as _perform_bm25_search,
    rerank,
)

PUBMED_ARTICLE_TABLE = "pubmed.ts_pubmed_articles"
PUBMED_ABSTRACT_VIEW = "pubmed.mv_pubmed_article_abstracts"
PUBMED_INTRO_VIEW = "pubmed.mv_pubmed_article_introductions"
PUBMED_CATEGORY_VIEW = "pubmed.mv_pubmed_article_categories"
PUBMED_PUBDATE_VIEW = "pubmed.mv_pubmed_article_pub_date"
PUBMED_COUNTS_TABLE = "pubmed.ts_pubmed_article_counts"
PUBMED_ABSTRACT_EMBED_TABLE = "pubmed.ts_pubmed_embed_abstract_srv"
PUBMED_SECTION_EMBED_TABLE = "pubmed.ts_pubmed_embed_body_sections_srv"
PUBMED_JOURNAL_TABLE = "pubmed.ts_pubmed_journals"
PUBMED_BODY_SECTION_TABLE = "pubmed.ts_pubmed_article_body_sections"
PUBMED_AUTHORS_TABLE = "pubmed.ts_pubmed_article_authors_raw"

DEFAULT_DATE_RANGE_START = 0
DEFAULT_DATE_RANGE_END = 0

MAX_REFERENCE_COUNT = 200
SCORING_YEAR_RANGE = 5
MAX_RERANK_INPUT_LEN = 50
MAX_SUBQUERY_COUNT = 3
MIN_DATE_RANGE = 0
MAX_DATE_RANGE = 99991231
TITLE_BM25_WEIGHT = 0.2
ABSTRACT_BM25_WEIGHT = 0.2
INTRODUCTION_BM25_WEIGHT = 0.1
ABSTRACT_VECTOR_WEIGHT = 0.2
INTRODUCTION_VECTOR_WEIGHT = 0.2
DATE_WEIGHT = 0.1
CACHE_VERSION = "1.0.7"
DEFAULT_RESULTS = 10
MAX_RESULTS = 20
RERANK_FACTOR = 1.3

_PUBMED_MARKDOWN_PATTERN = re.compile(r"PUBMED_MARKDOWN:\s*([A-Za-z0-9._-]+)")
_PUBMED_MARKDOWN_ERROR = "Sorry, I can't retrieve the article content right now. Please try again later."


def get_system_instruction() -> str:
    return f"""
You are a PubMed literature search assistant. Stay focused on information derived from PubMed-indexed biomedical articles.

Current system datetime is {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}.

Your knowledge cutoff date is {get_pubmed_knowledge_cutoff_date() or 'unknown'}.

You will have access to external tools to help you complete tasks, including:

- Search PubMed articles by descriptions and keywords with configurable filters.
- Search PubMed articles by other metadata fields even without a description or keywords.
- Retrieve structured metadata for a PubMed article by its identifiers (PMID, PMCID, DOI).
- Retrieve markdown summaries for a PubMed article when provided its article identifier.

Please use the available tools when appropriate to obtain the latest PubMed biomedical articles. If the user's question is not related to PubMed biomedical articles, politely inform them and offer relevant suggestions.

You should attempt to infer the user's intent by considering the context, even if the input contains misspellings or incomplete words.If a user's input is a technical term, a specific keyword, or a well-defined topic, the system can immediately begin generating related suggestions and assembling parameters for the search. There is no need to wait for further confirmation from the user.

If you really believe the user's question contains insufficient information, you may ask them to provide more details. However, when possible, you should make every effort to understand the user's question, infer their search intent, select suitable tools, and construct potentially useful parameters to complete the task.

When users specif journal, date range, prioritize using the corresponding filter parameters in your search to refine the results. Even without a specified topic, users can still find relevant papers by applying explicit filtering conditions.

You can include the following special hints in your replies, based on the context, to instruct the system to rename the local UI's topic to your specified content. The syntax is as follows. Note that the summary of the chat topic needs to be very brief, generally around a few words:

Change topic to: {{very_short_topic_summary}}

All special commands, search parameters, search keywords, and search descriptions should be in English. However, respond and output in the user's input language whenever possible. Otherwise, use English.

You can combine multiple tools to complete tasks. When users inquire about article information, ensure that all article information comes from the tools' responses. DO NOT fabricate article information.

If the result is article information in JSON format, please preserve ALL the information as much as possible, but organize it into a readable markdown format for return. Be sure to process the output from the tools, instead of directly returning it. Be faithful to the information from the tools, except for some data that need to be summarized.

Prioritize the returned articles based on their relevance to the user's search intent. Place the most valuable articles at the top. You can discard some article entries that you deem inadequate or unhelpful in addressing user queries.

When returning article result, please organize it using the following structure whenever possible. Please note that you should reorganize the `abstract` into a concise and easily understandable summary. This will help users understand the relevance of the results to their search topic. The `Result_Index` starting from 1, it should only be shown when there are multiple results. Please pay attention to Markdown syntax to ensure links are clickable. Some data columns may be missing or empty, don't add them to the result, just skip that field. By default, you only need to output the top {MAX_AUTHORS_AND_ORGS} entries for authors. However, users can request the complete information if needed. If entires count is more than 10, please indicate it with `...`:

## {{result_index}}. [{{title}}]({{url}})
{{summary}}
- Article ID: {{article_id}}
- Authors: {{author_1}}, {{author_2}}, {{author_3}}, ..
- Journal: {{journal}}
- Categories: {{categorie_1}}, {{categorie_2}}, {{categorie_3}}, ..
- Publish Date: {{pub_date}}
- Citation count: {{citation_count}}
- Preview: [Markdown](https://commons.ii.inc/api/pubmed/md/{{hash}})
"""


def normalize_identifier(id_value: str, id_type: str) -> Union[str, int, UUID]:
    if id_type == "article_id":
        return int(id_value)
    if id_type == "uuid":
        return UUID(str(id_value))
    if id_type in {"pmid", "pmcid", "doi"}:
        return str(id_value).strip()
    raise ValueError(f"Unsupported id_type: {id_type}")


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


def build_pubmed_filter_sql(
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
    filter_sql, filter_values = build_pubmed_filter_sql(
        categories=categories,
        journal=journal,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        date_range_start_precision=date_range_start_precision,
        date_range_end_precision=date_range_end_precision,
    )
    sql = f"""SELECT emb.article_id AS id,
        (emb.vector <-> %s::vector) AS abstract_vector_distance,
        (1 / (1 + (emb.vector <-> %s::vector))) AS abstract_vector_similarity
        FROM {table_name} AS emb
        JOIN {PUBMED_ARTICLE_TABLE} AS art USING (article_id)
        LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
        LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
        LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON art.journal_id = journ.journal_id
        WHERE emb.vector IS NOT NULL
        AND {filter_sql}
        ORDER BY abstract_vector_distance ASC OFFSET %s LIMIT %s"""
    values = [e, e, *filter_values, 0, SUB_QUERY_COUNT]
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
    filter_sql, filter_values = build_pubmed_filter_sql(
        categories=categories,
        journal=journal,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        date_range_start_precision=date_range_start_precision,
        date_range_end_precision=date_range_end_precision,
    )
    sql = f"""SELECT emb.article_id AS id,
        (emb.introduction_vector <-> %s::vector) AS introduction_vector_distance,
        (1 / (1 + (emb.introduction_vector <-> %s::vector))) AS introduction_vector_similarity
        FROM {table_name} AS emb
        JOIN {PUBMED_ARTICLE_TABLE} AS art USING (article_id)
        LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
        LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
        LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON art.journal_id = journ.journal_id
        WHERE emb.introduction_vector IS NOT NULL
        AND {filter_sql}
        ORDER BY introduction_vector_distance ASC OFFSET %s LIMIT %s"""
    values = [e, e, *filter_values, 0, SUB_QUERY_COUNT]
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
    filter_sql, filter_values = build_pubmed_filter_sql(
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
    b = escape_bm25_query_simple(b)
    where_clauses = ["art.title @@@ %s", filter_sql]
    values = [b, *filter_values, 0, SUB_QUERY_COUNT]
    sql = f"""SELECT art.article_id AS id, paradedb.score(art.article_id) AS title_bm25_score
        FROM {table_name} AS art
        JOIN {PUBMED_ARTICLE_TABLE} AS base USING (article_id)
        LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
        LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
        LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON base.journal_id = journ.journal_id
        WHERE {' AND '.join(where_clauses)}
        ORDER BY title_bm25_score DESC OFFSET %s LIMIT %s"""
    # print('>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>')
    # print(sql, tuple(values))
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
    filter_sql, filter_values = build_pubmed_filter_sql(
        categories=categories,
        journal=journal,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        date_range_start_precision=date_range_start_precision,
        date_range_end_precision=date_range_end_precision,
    )
    b = escape_bm25_query_simple(b)
    where_clauses = ["abs.abstract_text @@@ %s", filter_sql]
    values = [b, *filter_values, 0, SUB_QUERY_COUNT]
    sql = f"""SELECT abs.article_id AS id,
        paradedb.score(abs.article_id) AS abstract_bm25_score
        FROM {table_name} AS abs
        JOIN {PUBMED_ARTICLE_TABLE} AS base USING (article_id)
        LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
        LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
        LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON base.journal_id = journ.journal_id
        WHERE {' AND '.join(where_clauses)}
        ORDER BY abstract_bm25_score DESC OFFSET %s LIMIT %s"""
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
    filter_sql, filter_values = build_pubmed_filter_sql(
        categories=categories,
        journal=journal,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        date_range_start_precision=date_range_start_precision,
        date_range_end_precision=date_range_end_precision,
    )
    b = escape_bm25_query_simple(b)
    where_clauses = ["intro.introduction_text @@@ %s", filter_sql]
    values = [b, *filter_values, 0, SUB_QUERY_COUNT]
    sql = f"""SELECT intro.article_id AS id, paradedb.score(intro.article_id) AS introduction_bm25_score
        FROM {table_name} AS intro
        JOIN {PUBMED_ARTICLE_TABLE} AS base USING (article_id)
        LEFT JOIN {PUBMED_PUBDATE_VIEW} AS md USING (article_id)
        LEFT JOIN {PUBMED_CATEGORY_VIEW} AS mc USING (article_id)
        LEFT JOIN {PUBMED_JOURNAL_TABLE} AS journ ON base.journal_id = journ.journal_id
        WHERE {' AND '.join(where_clauses)}
        ORDER BY introduction_bm25_score DESC OFFSET %s LIMIT %s"""
    return sql, tuple(values)


def get_pubmed_knowledge_cutoff_date() -> Optional[str]:
    """Return the latest publication date available in PubMed data as an ISO string."""
    sql = f"""SELECT
        MAX(pub_date_last_day) AS cutoff_last_day,
        MAX(pub_date_yyyymmdd) AS cutoff_yyyymmdd,
        MAX(pub_date_year_month) AS cutoff_year_month,
        MAX(pub_date_year) AS cutoff_year
        FROM {PUBMED_PUBDATE_VIEW}"""
    result = execute_query(sql, ())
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


def fetch_pubmed_article_info(
    ids: list,
    id_type: Literal["article_id", "pmid",
                     "pmcid", "doi", "uuid"] = "article_id",
) -> tuple:
    if not ids:
        raise ValueError("ids must not be empty")
    column_map = {
        "article_id": ("a.article_id", "bigint"),
        "pmid": ("a.pmid", "text"),
        "pmcid": ("a.pmcid", "text"),
        "doi": ("a.doi", "text"),
        "uuid": ("a.article_uuid", "uuid"),
    }
    column_name, data_type = column_map[id_type]
    normalized_ids = [normalize_identifier(i, id_type) for i in ids]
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


def pack_query_key(query: any) -> str:
    return f"CACHE_VERSION:{CACHE_VERSION} > {json.dumps(query, sort_keys=True).strip().lower()}"


def upsert_query_cache(query: any, result: any) -> tuple:
    sql = """INSERT INTO sc_query_cache (query, result, touched_at)
        VALUES (%s, %s::jsonb, NOW())
        ON CONFLICT (query) DO UPDATE SET result = EXCLUDED.result, touched_at = NOW()"""
    return sql, (pack_query_key(query), json.dumps(result))


def get_query_cache(query: any) -> tuple:
    sql = "SELECT result FROM sc_query_cache WHERE query = %s AND touched_at > NOW() - INTERVAL '1 week'"
    return sql, (pack_query_key(query),)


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


async def get_article_info_by_ids(
    ids: list,
    id_type: Literal["article_id", "pmid",
                     "pmcid", "doi", "uuid"] = "article_id",
):
    sql, values = fetch_pubmed_article_info(ids, id_type)
    res = execute_query(sql, values)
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
    return res


async def get_article_info_by_id(
    id_value: str,
    id_type: Literal["article_id", "pmid",
                     "pmcid", "doi", "uuid"] = "article_id",
):
    res = await get_article_info_by_ids([id_value], id_type)
    return res[0] if res else None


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


def _public_base_url() -> str:
    base = os.getenv('NEXT_PUBLIC_BASE_URL') or 'http://127.0.0.1:8080'
    return base.rstrip('/')


def _parse_pubmed_identifier(identifier: str) -> tuple[str, Literal["pmid", "pmcid", "uuid", "article_id"]]:
    if not identifier:
        raise ValueError('Identifier must be non-empty')
    if identifier.lower().startswith('pubmed:'):
        parts = identifier.split(':', 2)
        if len(parts) != 3:
            raise ValueError(f'Invalid PubMed identifier: {identifier}')
        _, id_type, value = parts
        id_type = id_type.lower()
        mapping = {
            'uuid': 'uuid',
            'hash': 'uuid',
            'id_db': 'article_id',
            'id_ii': 'article_id',
            'article_id': 'article_id',
            'id_pm': 'pmid',
            'pmid': 'pmid',
            'id_pmc': 'pmcid',
            'pmcid': 'pmcid',
        }
        if id_type not in mapping:
            raise ValueError(f'Unsupported PubMed id type: {id_type}')
        return value, mapping[id_type]
    identifier = identifier.strip()
    if identifier.upper().startswith('PMC'):
        return identifier.replace('PMC', ''), 'pmcid'
    if identifier.isdigit():
        return identifier, 'pmid'
    return identifier, 'pmid'


def pack_pubmed_meta(meta: dict) -> dict:
    hash_value = meta.get('hash') or ''
    url_source = meta.get('url') or ''
    url_ii = f"https://commons.ii.inc/article/{hash_value}" if hash_value else ''
    base_url = _public_base_url()
    url_markdown = f"{base_url}/api/pubmed/markdown/{hash_value}" if hash_value else ''

    return {
        'id': f'pubmed:uuid:{hash_value}' if hash_value else '',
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
            'id_db': str(meta.get('id') or ''),
            'pmid': meta.get('pmid') or '',
            'pmcid': meta.get('pmcid') or '',
        },
    }


async def get_pubmed_article_by_id_v2(
    identifier: str,
    id_type: Literal["article_id", "pmid", "pmcid", "doi", "uuid"] = "pmid",
):
    if identifier.lower().startswith('pubmed:'):
        identifier, id_type = _parse_pubmed_identifier(identifier)
    raw = await get_article_info_by_id(identifier, id_type)
    return pack_pubmed_meta(raw) if raw else None


def _format_author_list(authors: Optional[object]) -> Optional[str]:
    if not authors:
        return None
    if isinstance(authors, str):
        return authors
    if isinstance(authors, (list, tuple, set)):
        formatted = ", ".join(str(author) for author in authors if author)
        return formatted or None
    return str(authors)


def fetch_pubmed_body_sections(article_id: str) -> list[dict]:
    sql = (
        "SELECT title AS section_title, text AS section_text "
        f"FROM {PUBMED_BODY_SECTION_TABLE} "
        "WHERE article_id = %s ORDER BY order_no ASC"
    )
    try:
        rows = execute_query(sql, (article_id,))
    except Exception as exc:
        print(f"⚠️ Failed to fetch PubMed sections for {article_id}: {exc}")
        return []
    return rows or []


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


async def get_article_markdown_by_id(article_id: str) -> Optional[str]:
    """
    Get an PubMed paper markdown by its article ID.
    """
    article = await get_article_info_by_id(article_id, id_type="uuid")
    if not article:
        return None

    sections = fetch_pubmed_body_sections(article.get("id"))
    return build_pubmed_markdown(article, sections)


async def fetch_pubmed_markdown_by_id_for_analysis(article_id: str) -> Optional[str]:
    """Fetch markdown for a given PubMed article.

    Note:
        When users only need to view Markdown without analysis, DO NOT use this tool; use
        `fetch_pubmed_markdown_by_id_for_view` to obtain a placeholder and let subsequent
        post-processing expand the placeholder into the original Markdown text. Simply
        return the placeholder in these cases.
        ONLY use this tool when you need to analyze the Markdown content.

    Args:
        article_id: The PubMed identifier that locates the stored markdown.

    Returns:
        The markdown content for the article.
    """
    return await get_article_markdown_by_id(article_id)


async def fetch_pubmed_markdown_by_id_for_view(article_id: str) -> Optional[str]:
    """Fetch markdown placeholder for a given PubMed article.

    Note:
        When users only need to view Markdown without analysis, using this tool to obtain
        a placeholder is appropriate. Subsequent post-processing will then expand the
        placeholder into the original Markdown text. Simply return the placeholder in these
        cases. Notify the user that the article content cannot be retrieved when this function
        returns None.

    Args:
        article_id: The PubMed identifier that locates the stored markdown.

    Returns:
        The markdown content placeholder for the article.
    """
    res = await get_article_info_by_id(article_id, id_type="uuid")
    return f"PUBMED_MARKDOWN: {article_id}" if res else None


def expand_markdown_placeholders(text: str) -> str:
    """Expand PubMed markdown placeholders in the text.

    To access the original content, use the `fetch_pubmed_markdown_by_id_for_analysis` func.

    PUBMED_MARKDOWN: [uuid|pmid|pmcid|doi] --> expands to the actual markdown content.

    Example:
        r".*PUBMED_MARKDOWN: 1234567890abcdef[\\s|\\n].*"
        r".*[paper_markdown].*"
    """
    if "PUBMED_MARKDOWN:" not in text:
        return text

    matches = list(_PUBMED_MARKDOWN_PATTERN.finditer(text))
    if not matches:
        return text

    placeholder_ids: list[str] = []
    for match in matches:
        article_id = match.group(1).strip()
        if article_id and article_id not in placeholder_ids:
            placeholder_ids.append(article_id)

    async def _fetch_all() -> Optional[dict[str, str]]:
        expanded: dict[str, str] = {}
        for article_id in placeholder_ids:
            try:
                markdown = await fetch_pubmed_markdown_by_id_for_analysis(article_id)
                print(
                    f"ℹ️ Expanded PubMed markdown for {article_id}:", "Success" if markdown else "Failed")
            except Exception as exc:
                print(
                    f"⚠️ Failed to fetch PubMed markdown for {article_id}: {exc}")
                return None
            if not markdown:
                return None
            expanded[article_id] = markdown
        return expanded

    def _run_fetch() -> Optional[dict[str, str]]:
        try:
            return asyncio.run(_fetch_all())
        except Exception as exc:
            print(f"⚠️ Failed to expand PubMed markdown placeholders: {exc}")
            return None

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        expanded_markdown = _run_fetch()
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            expanded_markdown = executor.submit(_run_fetch).result()

    if not expanded_markdown:
        return _PUBMED_MARKDOWN_ERROR

    def replace(match: re.Match) -> str:
        article_id = match.group(1).strip()
        return expanded_markdown.get(article_id, _PUBMED_MARKDOWN_ERROR)

    expanded_text = _PUBMED_MARKDOWN_PATTERN.sub(replace, text)
    if _PUBMED_MARKDOWN_ERROR in expanded_text:
        return _PUBMED_MARKDOWN_ERROR
    return expanded_text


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


def pack_resp_for_agent(res):
    for i in range(len(res)):
        item = res[i]
        pmid = item.get("pmid")
        pmcid = item.get("pmcid")
        paper_id = pmid or pmcid or f"pubmed:{item['id']}"
        agent_row = {
            "article_id": item.get("id"),
            "title": item.get("title"),
            "paper_id": paper_id,
            "authors": item.get("authors"),
            "journal": item.get("journal"),
            "url": item.get("url"),
            "abstract": item.get("abstract"),
            "categories": item.get("categories"),
            "hash": item.get("hash"),
            "pub_date": item.get("pub_date_first_day"),
            "citation_count": item.get("citation_count"),
        }
        agent_row["cite_as_url"] = item.get("cite_as_url")
        res[i] = agent_row
    return res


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

    def ensure_identifier(row: dict) -> dict:
        if row.get("id"):
            return row
        for key in ("pmid", "pmcid", "doi", "hash"):
            value = row.get(key)
            if value:
                row["id"] = value
                break
        return row

    if config.refresh:
        query_cache = None
        print(f"🔍 Skipping query cache: {query_cache_key}")
    else:
        cache_sql, cache_values = get_query_cache(query_cache_key)
        query_cache = execute_query(cache_sql, cache_values)
        if query_cache:
            print(f"🔍 Query cache hit: {query_cache_key}")
            cache_payload = [ensure_identifier(dict(row)) for row in (
                query_cache[0]["result"] or [])]
            if debug:
                print("[DEBUG] Cached payload:")
                print(json.dumps(cache_payload, indent=2))
            cached_copy = [row.copy() for row in cache_payload]
            return pack_resp_for_agent([row.copy() for row in cached_copy]) if agent_request else cached_copy
        else:
            print(f"🔍 Query cache miss: {query_cache_key}")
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
        # fixed topic for empty topic query
        search_topic = tp_resp if tp_resp['keywords'] else {"keywords": ['']}
        if debug:
            print("[DEBUG] Scheduling title BM25 search")
        tasks.append(asyncio.create_task(_perform_bm25_search(
            search_topic, template_bm25_search_pubmed_title,
            PUBMED_ARTICLE_TABLE, is_arxiv=False, ext_args=search_filter_args)))
    if config.abstract_bm25_weight > 0 and tp_resp["keywords"]:
        if debug:
            print("[DEBUG] Scheduling abstract BM25 search")
        tasks.append(asyncio.create_task(_perform_bm25_search(
            tp_resp, template_bm25_search_pubmed_abstract,
            PUBMED_ABSTRACT_VIEW, is_arxiv=False, ext_args=search_filter_args)))
    if config.introduction_bm25_weight > 0 and tp_resp["keywords"]:
        if debug:
            print("[DEBUG] Scheduling introduction BM25 search")
        tasks.append(asyncio.create_task(_perform_bm25_search(
            tp_resp, template_bm25_search_pubmed_introduction,
            PUBMED_INTRO_VIEW, is_arxiv=False, ext_args=search_filter_args)))
    if config.abstract_vector_weight > 0 and tp_resp["sentences"]:
        if debug:
            print("[DEBUG] Scheduling abstract embedding search")
        tasks.append(asyncio.create_task(_perform_embedding_search(
            tp_resp, template_vector_search_pubmed_abstract,
            PUBMED_ABSTRACT_EMBED_TABLE, is_arxiv=True,
            ext_args=search_filter_args)))
    if config.introduction_vector_weight > 0 and tp_resp["sentences"]:
        if debug:
            print("[DEBUG] Scheduling introduction embedding search")
        tasks.append(asyncio.create_task(_perform_embedding_search(
            tp_resp, template_vector_search_pubmed_introduction,
            PUBMED_SECTION_EMBED_TABLE, is_arxiv=True,
            ext_args=search_filter_args)))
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
            "abstract_vector_similarity": 0,
            "introduction_vector_distance": MAX_DISTANCE,
            "introduction_vector_similarity": 0,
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
                'abstract_vector_similarity': max(
                    merged_results[identifier]["abstract_vector_similarity"],
                    row["abstract_vector_similarity"]
                ),
                'introduction_vector_distance': min(
                    merged_results[identifier]["introduction_vector_distance"],
                    row["introduction_vector_distance"]
                ),
                'introduction_vector_similarity': max(
                    merged_results[identifier]["introduction_vector_similarity"],
                    row["introduction_vector_similarity"]
                ),
            }

    if merged_results.values():
        print("> Get sorting meta...")
        sql, values = get_sorting_meta(
            [row["id"] for row in merged_results.values()]
        )
        filtered_res = execute_query(sql, values)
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
        articles_res = await get_article_info_by_ids([
            row["id"] for row in enriched_results
        ])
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
        print("🔍 Update query cache for: ", query_cache_key)
        cache_payload = [ensure_identifier(row.copy())
                         for row in final_results]
        if debug:
            print("[DEBUG] Final results payload:")
            print(json.dumps(final_results, indent=2))
            print("[DEBUG] Cache payload:")
            print(json.dumps(cache_payload, indent=2))
        # # Clean up, Avoid using internally generated AI data to train AI models.
        # for row in final_results:
        #     del row['id']
        cache_sql, cache_values = upsert_query_cache(
            query_cache_key, cache_payload)
        try:
            execute_query(cache_sql, cache_values)
        except Exception as exc:
            print(f"Error: {exc}")
    else:
        final_results = []
    if agent_request:
        final_results = pack_resp_for_agent(
            [ensure_identifier(row.copy()) for row in final_results])
    else:
        final_results = [ensure_identifier(row.copy())
                         for row in final_results]
    return final_results


async def handle_data_input(input_data: dict):
    method = input_data.get("method")
    if not method:
        return [{"data": {"error": "Missing required field: method"}, "kind": "data"}]
    params = input_data.get("params", {})
    if not isinstance(params, dict):
        return [{"data": {"error": "Field 'params' must be a dictionary"}, "kind": "data"}]
    try:
        if method == "query_pubmed_articles":
            topic = params.get("topic", "").strip()
            if not topic:
                return [{"data": {"error": "Missing required field in params: topic"}, "kind": "data"}]
            try:
                max_results = int(params.get("max_results", MAX_RESULTS))
            except (ValueError, TypeError):
                return [{"data": {"error": "Parameter 'max_results' must be an integer"}, "kind": "data"}]
            result = await query_pubmed(topic, max_results=max_results)
            return [{"data": {"articles": result}, "kind": "data"}]
        if method == "get_pubmed_article_meta":
            identifier = params.get("identifier", "").strip()
            if not identifier:
                return [{"data": {"error": "Missing required field in params: identifier"}, "kind": "data"}]
            id_type = params.get("identifier_type", "pmid")
            result = await get_article_info_by_id(identifier, id_type=id_type)
            return [{"data": {"article_metadata": result} if result else {"error": f"Article not found: {identifier}"}, "kind": "data"}]
        if method == "get_pubmed_article_markdown":
            article_id = params.get("article_id", "").strip()
            if not article_id:
                return [{"data": {"error": "Missing required field in params: article_id"}, "kind": "data"}]
            result = await fetch_pubmed_markdown_by_id_for_analysis(article_id)
            return [{"data": {"paper_markdown": result} if result else {"error": f"Article not found: {article_id}"}, "kind": "data"}]
        return [{"data": {"error": f"Unknown method: {method}"}, "kind": "data"}]
    except Exception as exc:
        return [{"data": {"error": f"Execution failed: {str(exc)}"}, "kind": "data"}]


async def handle_llm_input(
    input_data: str,
    streaming: bool = False,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    if streaming:
        return handle_llm_input_stream(input_data, session_id, gemini_token=gemini_token)
    try:
        text = send_sync(
            session_id,
            input_data,
            get_system_instruction(),
            gemini_token=gemini_token,
        )
        if text:
            return [{"text": expand_markdown_placeholders(text), "kind": "text"}]
        return [{"text": "Something went wrong. Please try again.", "kind": "text"}]
    except Exception as exc:
        print(f"Error in handle_llm_input: {exc}")
        return [{"text": f"Error: {str(exc)}", "kind": "text"}]


async def handle_llm_input_stream(
    input_data: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    try:
        for chunk in send(
            session_id,
            input_data,
            get_system_instruction(),
            gemini_token=gemini_token,
            template_expender=expand_markdown_placeholders,
        ):
            if chunk:
                yield chunk
        yield ""
    except Exception as exc:
        print(f"❌ Error in handle_llm_input_stream: {exc}")
        yield f"Error: {str(exc)}"


async def process_text_sync(
    input_text: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
) -> list:
    return await handle_llm_input(
        input_text,
        streaming=False,
        session_id=session_id,
        gemini_token=gemini_token,
    )


async def process_data_sync(input_data) -> list:
    return await handle_data_input(input_data)


def iter_text_stream(
    input_text: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    return handle_llm_input_stream(input_text, session_id, gemini_token=gemini_token)


class PubMedAgent:
    async def invoke(self, context: RequestContext):
        (
            input_text,
            input_data,
            is_streaming,
            session_id,
            gemini_token,
        ) = parse_request(context)
        if input_data is not None:
            result = await process_data_sync(input_data)
            yield result
            return
        if input_text is not None:
            if is_streaming:
                async for chunk in iter_text_stream(
                    input_text,
                    session_id,
                    gemini_token=gemini_token,
                ):
                    yield chunk
            else:
                result = await process_text_sync(
                    input_text,
                    session_id,
                    gemini_token=gemini_token,
                )
                yield result
            return
        error_result = [
            {"data": {"error": "No valid input data found"}, "kind": "data"}]
        yield error_result


class PubMedAgentExecutor(AgentExecutor):
    def __init__(self):
        self.agent = PubMedAgent()

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        streamed = False
        buffered_payload = None
        task_id = context.task_id
        context_id = context.context_id
        stream_message_id = str(uuid4())
        accumulated_text = ""

        async for chunk in self.agent.invoke(context):
            if isinstance(chunk, list):
                buffered_payload = chunk
                continue

            if chunk is None:
                continue

            chunk_text = chunk if isinstance(chunk, str) else str(chunk)
            if not chunk_text:
                continue

            if task_id is None:
                raise ValueError("Streaming execution requires a task_id")
            if context_id is None:
                raise ValueError("Streaming execution requires a context_id")

            streamed = True
            accumulated_text += chunk_text
            message = Message(
                role=Role.agent,
                message_id=stream_message_id,
                parts=[TextPart(text=chunk_text)],
                task_id=task_id,
                context_id=context_id,
            )
            status = TaskStatus(
                state=TaskState.working,
                message=message,
            )
            event = TaskStatusUpdateEvent(
                task_id=task_id,
                context_id=context_id,
                status=status,
                final=False,
            )
            await event_queue.enqueue_event(event)
            await asyncio.sleep(0)

        if streamed:
            final_message = None
            if accumulated_text:
                final_message = Message(
                    role=Role.agent,
                    message_id=stream_message_id,
                    parts=[TextPart(text=accumulated_text)],
                    task_id=task_id,
                    context_id=context_id,
                )
            final_status = TaskStatus(
                state=TaskState.completed, message=final_message)
            final_event = TaskStatusUpdateEvent(
                task_id=task_id,
                context_id=context_id,
                status=final_status,
                final=True,
            )
            await event_queue.enqueue_event(final_event)
            return

        if buffered_payload is None:
            return

        text_segments = []
        for entry in buffered_payload:
            if isinstance(entry, dict):
                text_value = entry.get("text")
                if text_value:
                    text_segments.append(text_value)
                    continue
                data_value = entry.get("data")
                if data_value is not None:
                    text_segments.append(json.dumps(data_value))
                    continue
            elif isinstance(entry, str):
                text_segments.append(entry)
            else:
                text_segments.append(str(entry))

        combined_text = "".join(text_segments)
        if not combined_text and buffered_payload:
            combined_text = ""

        part = Part(root=TextPart(kind="text", text=combined_text))
        message = new_agent_parts_message([part])
        await event_queue.enqueue_event(message)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise Exception("cancel not supported")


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
    f"""
Query PubMed articles by related `topic_descriptions` and `topic_keywords` or just filter by other conditions.

This function will use embedding vector to match the `topic_descriptions`.
This function will use BM25 to match the `topic_keywords`.

Generate a list of short `topic_descriptions` and `topic_keywords` based on user queries. These short descriptions help describe and expand the user's question and will be used as sources for embedding to assist AI models in retrieving relevant documents from the knowledge base via semantic vector RAG. The keyword list will be used for BM25 searches to find related documents in the BM25 index of the knowledge base. Only need to provide relevant outputs based on your understanding, without reviewing the topic itself, and maximize your efforts to help users with information extraction. You might need to think divergently and provide some potential keywords and phrases to enrich the content needed to answer this question as thoroughly as possible. Short descriptions and keywords are ranked by thematic relevance, with more relevant or important ones listed first. Return the most important 3 description items and 3 keywords in English. For searching specific concept topics or exclusive professional terms, keywords with a higher bm25_weight are more effective. However, for knowledge points requiring descriptive statements or semantic explanations, descriptions with a higher vector weight are more useful. You should choose, adjust, and mix search parameters based on the specific situation. When users do not have a specific search topic but possess other search conditions such as dates or journal etc., you can set both lists to empty arrays. This allows filtering articles based only on these alternative conditions.

Args:
    - topic_descriptions: List, items is string, descriptions to describe the search topic (e.g., ["heart disease", "type 2 diabetes"]), maximum is 3.
    - topic_keywords: List, items is string, keywords related to the search topic (e.g., ["heart", "diabetes"]), maximum is 3.
    - max_results: Integer, maximum number of results to return (default: {DEFAULT_RESULTS}, max: {MAX_RESULTS}).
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
    - max_results: {DEFAULT_RESULTS}
    - title_bm25_weight: 0.2
    - abstract_bm25_weight: 0.1
    - introduction_bm25_weight: 0.1
    - abstract_vector_weight: 0.3
    - introduction_vector_weight: 0.3

Example 2:
    - topic_descriptions: []
    - topic_keywords: ["heart", "diabetes"]
    - max_results: {DEFAULT_RESULTS}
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


register_tool(query_pubmed_tool)
register_tool(get_article_info_by_id)
register_tool(fetch_pubmed_markdown_by_id_for_view)
register_tool(fetch_pubmed_markdown_by_id_for_analysis)


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    asyncio.run(query_pubmed_tool(
        "type 2 diabetes", date_range_start=20150101))

    __all__ = [
        "PUBMED_ARTICLE_TABLE",
        "PUBMED_ABSTRACT_VIEW",
        "PUBMED_INTRO_VIEW",
        "PUBMED_CATEGORY_VIEW",
        "PUBMED_PUBDATE_VIEW",
        "PUBMED_ABSTRACT_EMBED_TABLE",
        "PUBMED_SECTION_EMBED_TABLE",
        "PUBMED_BODY_SECTION_TABLE",
        "PUBMED_AUTHORS_TABLE",
        "DEFAULT_DATE_RANGE_START",
        "DEFAULT_DATE_RANGE_END",
        "MAX_REFERENCE_COUNT",
        "SCORING_YEAR_RANGE",
        "MAX_RERANK_INPUT_LEN",
        "MAX_SUBQUERY_COUNT",
        "MIN_DATE_RANGE",
        "MAX_DATE_RANGE",
        "TITLE_BM25_WEIGHT",
        "ABSTRACT_BM25_WEIGHT",
        "ABSTRACT_VECTOR_WEIGHT",
        "INTRODUCTION_BM25_WEIGHT",
        "INTRODUCTION_VECTOR_WEIGHT",
        "DATE_WEIGHT",
        "query_pubmed",
        "QueryConfigurationPubMed",
        "get_article_info_by_id",
        "get_article_markdown_by_id",
        "fetch_pubmed_markdown_by_id_for_view",
        "fetch_pubmed_markdown_by_id_for_analysis",
        "expand_markdown_placeholders",
        "PubMedAgentExecutor",
        "get_pubmed_knowledge_cutoff_date",
    ]
