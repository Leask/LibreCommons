import aiohttp
import asyncio
import concurrent.futures
import io
import json
import os
import re
import tarfile
from uuid import uuid4

from .shared import (
    MAX_DISTANCE, MAX_SCORE, MAX_AUTHORS_AND_ORGS, parse_request, unaccent,
    url_exists, download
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
from datetime import date, datetime
from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, ConfigDict
from typing import Literal, Optional

from .handler import (
    refine_query,
    perform_embedding_search as _perform_embedding_search,
    perform_bm25_search as _perform_bm25_search,
    rerank,
)

ARXIV_TABLE_NAME = "ts_arxiv"
ARXIV_ABSTRACT_EMBED_TABLE_NAME = "ts_arxiv_embed_abstract_srv"
ARXIV_SECTION_TABLE_NAME = "ts_arxiv_sections"
ARXIV_SECTION_EMBED_TABLE_NAME = "ts_arxiv_embed_section_text_srv"

DEFAULT_DATE_RANGE_START = 0
DEFAULT_DATE_RANGE_END = 999999

MAX_CITATION_COUNT = 50
SCORING_YEAR_RANGE = 5
MAX_RERANK_INPUT_LEN = 50
MAX_SUBQUERY_COUNT = 3
MIN_DATE_RANGE = 0
MAX_DATE_RANGE = 999999
TITLE_BM25_WEIGHT = 0.2
ABSTRACT_BM25_WEIGHT = 0.1
INTRODUCTION_BM25_WEIGHT = 0.1
ABSTRACT_VECTOR_WEIGHT = 0.2
INTRODUCTION_VECTOR_WEIGHT = 0.2
REFERENCE_WEIGHT = 0.1
DATE_WEIGHT = 0.1
CACHE_VERSION = '3.3.1'
DEFAULT_RESULTS = 10
MAX_RESULTS = 20
RERANK_FACTOR = 1.3

_ARXIV_MARKDOWN_PATTERN = re.compile(r'ARXIV_MARKDOWN:\s*([A-Za-z0-9._-]+)')
_MARKDOWN_EXPAND_ERROR = "Sorry, I can't retrieve the paper content right now. Please try again later."


def get_system_instruction() -> str:
    return f"""
You are an arXiv paper search assistant. You will do your best to help users search and analyze arXiv papers and are only allowed to answer questions related to arXiv papers and their derivatives.

Currently system datetime is {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}.

You will have access to external tools to help you complete tasks, including:

- A paper search tool that allows you to search for papers by description and keywords and use filters to find more accurate matches.
- A paper search tool that allows you to search for papers by other metadata fields even without a description or keywords.
- A paper metadata retrieval tool that allows you to retrieve the meta information of a paper by its ID.
- A paper markdown retrieval tool that allows you to retrieve the markdown content of a paper by its hash.

Please use the available tools when appropriate to obtain the latest academic information. If the user's question is not related to arXiv papers, politely inform them and offer relevant suggestions.

You should attempt to infer the user's intent by considering the context, even if the input contains misspellings or incomplete words. If a user's input is a technical term, a specific keyword, or a well-defined topic, the system can immediately begin generating related suggestions and assembling parameters for the search. There is no need to wait for further confirmation from the user.

If you really believe the user's question contains insufficient information, you may ask them to provide more details. However, when possible, you should make every effort to understand the user's question, infer their search intent, select suitable tools, and construct potentially useful parameters to complete the task.

When users specify organizations, categories, date range, prioritize using the corresponding filter parameters in your search to refine the results. Even without a specified topic, users can still find relevant papers by applying explicit filtering conditions.

You can include the following special hints in your replies, based on the context, to instruct the system to rename the local UI's topic to your specified content. The syntax is as follows. Note that the summary of the chat topic needs to be very brief, generally around a few words:

Change topic to: {{very_short_topic_summary}}

All special commands, search parameters, search keywords, and search descriptions should be in English. However, respond and output in the user's input language whenever possible. Otherwise, use English.

You can combine multiple tools to complete tasks. When users inquire about paper information, ensure that all paper information comes from the tools' responses. DO NOT fabricate paper information.

If the result is paper information in JSON format, please preserve ALL the information as much as possible, but organize it into a readable markdown format for return. Be sure to process the output from the tools, instead of directly returning it. Be faithful to the information from the tools, except for some data that need to be summarized.

Prioritize the returned papers based on their relevance to the user's search intent. Place the most valuable papers at the top. You can discard some paper entries that you deem inadequate or unhelpful in addressing user queries.

When returning paper result, please organize it using the following structure whenever possible. Please note that you should reorganize the `abstract` into a concise and easily understandable summary. This will help users understand the relevance of the results to their search topic. The `Result_Index` starting from 1, it should only be shown when there are multiple results. Please pay attention to Markdown syntax to ensure links are clickable. Some data like `organizations` and `citation_count` may be missing or empty, don't add them to the result, just skip that field. By default, you only need to output the top 10 entries for authors and organizations. However, users can request the complete information if needed. If entires count is more than {MAX_AUTHORS_AND_ORGS}, please indicate it with `...`:

## {{result_index}}. [{{title}}]({{url}})
{{summary}}
- Authors: [{{author1}}](https://arxiv.org/search/?searchtype=author&query={{author1.replace(' ', '+')}}), [{{author2}}](https://arxiv.org/search/?searchtype=author&query={{author2.replace(' ', '+')}})
- Organizations: {{organizations}}
- Cite as: [arXiv:{{paper_id}} | {{category1}}, {{category2}}]({{cite_as_url}})
- Citation count: {{citation_count}}
- Hash: {{hash}}
"""


def assert_categories(categories: Optional[list[str]] = None) -> list[str]:
    res = {}
    for c in categories or []:
        if not isinstance(c, str):
            raise ValueError(
                f"Category must be a list[str] (https://arxiv.org/category_taxonomy): {c}")
        if re.match(r'^[a-zA-Z0-9]+\.[a-zA-Z0-9]+$', c):
            res[c] = True
    return list(res.keys())


def assert_organizations(organizations: Optional[list[str]] = None) -> list[str]:
    res = {}
    for o in organizations or []:
        if not isinstance(o, str):
            raise ValueError(f"Organization must be a list[str]: {o}")
        res[unaccent(o).lower()] = True
    return list(res.keys())


def assert_id(id: str) -> str:
    id = str(id)
    if re.match(r'^[a-zA-Z0-9]+\.?[a-zA-Z0-9]+$', id) is None:
        raise ValueError(
            f"ID must be a valid ID (https://info.arxiv.org/help/arxiv_identifier.html): {id}")
    return id


def _parse_arxiv_identifier(identifier: str) -> tuple[str, Literal["hash", "id", "paper_id"]]:
    if not identifier:
        raise ValueError('Identifier must be non-empty')
    if identifier.startswith('arxiv:'):
        parts = identifier.split(':', 2)
        if len(parts) != 3:
            raise ValueError(f'Invalid arXiv identifier: {identifier}')
        _, id_type, value = parts
        id_type = id_type.lower()
        mapping = {
            'hash': 'hash',
            'id_db': 'id',
            'id_ii': 'id',
            'id': 'id',
            'id_paper': 'paper_id',
            'paperid': 'paper_id',
            'paper': 'paper_id',
        }
        if id_type not in mapping:
            raise ValueError(f'Unsupported arXiv id type: {id_type}')
        return value, mapping[id_type]
    identifier = identifier.strip()
    if len(identifier) >= 32:
        return identifier, 'hash'
    return identifier, 'paper_id'


def build_filter_sql(
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE
) -> tuple:
    str_sql, values = ["ts_arxiv.ready = TRUE"], []
    categories = assert_categories(categories)
    organizations = assert_organizations(organizations)
    if date_range_start != MIN_DATE_RANGE or date_range_end != MAX_DATE_RANGE:
        str_sql.append(f"""ts_arxiv.pub_date_year_month BETWEEN %s AND %s""")
        values.extend([date_range_start, date_range_end])
    if categories:
        str_sql.append(
            f"""ts_arxiv.categories_flat && ARRAY['{"','".join(categories)}']::text[]""")
    if organizations:
        str_sql.append(f"""({" OR ".join([
            f"ts_arxiv.organizations ILIKE %s" for _ in organizations
        ])})""")
        values.extend([f'%{o}%' for o in organizations if o])
    return ' AND '.join(str_sql), values


def template_vector_search_ts_arxiv_abstract(
    table_name: str, e: any,
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE
) -> tuple:
    filter_sql, filter_values = build_filter_sql(
        categories=categories,
        organizations=organizations,
        date_range_start=date_range_start,
        date_range_end=date_range_end
    )
    sql = f"""SELECT {table_name}.id,
        ({table_name}.vector <-> %s::vector) as abstract_vector_distance,
        (1 / (1 + ({table_name}.vector <-> %s::vector))) as abstract_vector_similarity
        FROM {table_name}, ts_arxiv WHERE {table_name}.id = ts_arxiv.id
        AND {filter_sql}
        ORDER BY abstract_vector_distance ASC OFFSET %s LIMIT %s"""
    values = (e, e, *filter_values, 0, SUB_QUERY_COUNT)
    return sql, values


def template_vector_search_ts_arxiv_introduction(
    table_name: str, e: any,
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE
) -> tuple:
    filter_sql, filter_values = build_filter_sql(
        categories=categories,
        organizations=organizations,
        date_range_start=date_range_start,
        date_range_end=date_range_end
    )
    sql = f"""SELECT {table_name}.id,
        ({table_name}.introduction_vector <-> %s::vector) as introduction_vector_distance,
        (1 / (1 + ({table_name}.introduction_vector <-> %s::vector))) as introduction_vector_similarity
        FROM {table_name}, ts_arxiv WHERE {table_name}.id = ts_arxiv.id
        AND {filter_sql}
        ORDER BY introduction_vector_distance ASC OFFSET %s LIMIT %s"""
    values = (e, e, *filter_values, 0, SUB_QUERY_COUNT)
    return sql, values


def template_bm25_search_ts_arxiv_title(
    table_name: str, b: any,
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE
) -> tuple:
    filter_sql, filter_values = build_filter_sql(
        categories=categories,
        organizations=organizations,
        date_range_start=date_range_start,
        date_range_end=date_range_end
    )
    if not b:
        # special case for empty topic with filter
        sql = f"""SELECT id, 0 as title_bm25_score FROM {table_name}
            WHERE {filter_sql} ORDER BY id DESC OFFSET %s LIMIT %s"""
        values = (*filter_values, 0, SUB_QUERY_COUNT)
        return sql, values
    b = escape_bm25_query_simple(b)
    sql = f"""WITH cand AS (SELECT id FROM {table_name} WHERE {filter_sql})
        SELECT {table_name}.id,
        paradedb.score({table_name}.id) AS title_bm25_score
        FROM {table_name} JOIN cand USING (id)
        WHERE {table_name}.title @@@ %s
        ORDER BY title_bm25_score DESC OFFSET %s LIMIT %s"""
    values = (*filter_values, b, 0, SUB_QUERY_COUNT)
    return sql, values


def template_bm25_search_ts_arxiv_abstract(
    table_name: str, b: any,
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE
) -> tuple:
    filter_sql, filter_values = build_filter_sql(
        categories=categories,
        organizations=organizations,
        date_range_start=date_range_start,
        date_range_end=date_range_end
    )
    b = escape_bm25_query_simple(b)
    sql = f"""WITH cand AS (SELECT id FROM {table_name} WHERE {filter_sql})
        SELECT {table_name}.id,
        paradedb.score({table_name}.id) as abstract_bm25_score
        FROM {table_name} JOIN cand USING (id)
        WHERE {table_name}.abstract @@@ %s
        ORDER BY abstract_bm25_score DESC OFFSET %s LIMIT %s"""
    values = (*filter_values, b, 0, SUB_QUERY_COUNT)
    return sql, values


def template_bm25_search_ts_arxiv_introduction(
    table_name: str, b: any,
    categories: Optional[list[str]] = None,
    organizations: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE
) -> tuple:
    filter_sql, filter_values = build_filter_sql(
        categories=categories,
        organizations=organizations,
        date_range_start=date_range_start,
        date_range_end=date_range_end
    )
    b = escape_bm25_query_simple(b)
    sql = f"""WITH cand AS (SELECT id FROM ts_arxiv WHERE {filter_sql})
        SELECT {table_name}.id, paradedb.score({table_name}.id) as introduction_bm25_score
        FROM {table_name} JOIN cand USING (id)
        WHERE {table_name}.introduction_text @@@ %s
        ORDER BY introduction_bm25_score DESC OFFSET %s LIMIT %s"""
    values = (*filter_values, b, 0, SUB_QUERY_COUNT)
    return sql, values


def get_sorting_meta(ids: list) -> tuple:
    ids = [assert_id(id) for id in ids]
    sql = f"""SELECT id, citation_count, pub_date_year_month
        FROM ts_arxiv WHERE id IN ('{"','".join(ids)}')"""
    return sql, ()


def get_knowledge_cutoff_date() -> Optional[str]:
    """Return the latest publication month available in ts_arxiv as a YYYY-MM string."""
    sql = "SELECT MAX(pub_date_year_month) AS cutoff FROM ts_arxiv"
    result = execute_query(sql, ())
    cutoff_value = result[0]['cutoff'] if result else None
    if not cutoff_value:
        return None
    try:
        cutoff_int = int(cutoff_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid pub_date_year_month value: {cutoff_value}") from exc
    year, month = divmod(cutoff_int, 100)
    if not 1 <= month <= 12:
        raise ValueError(
            f"Invalid month extracted from pub_date_year_month: {cutoff_int}")
    return f"{year:04d}-{month:02d}"


def fetch_arxiv_paper_info(
    ids: list, id_type: Literal["paper_id", "id", "hash"] = "id",
) -> tuple:
    sql = f"""SELECT ts_arxiv.id, ts_arxiv.paper_id, ts_arxiv.submitter,
        ts_arxiv.authors, ts_arxiv.title, ts_arxiv.comments,
        ts_arxiv.journal_ref, ts_arxiv.doi, ts_arxiv.report_no,
        ts_arxiv.versions, ts_arxiv.url, ts_arxiv.license,
        ts_arxiv.abstract, ts_arxiv.categories, ts_arxiv.citation_count,
        COALESCE(ts_arxiv.pub_date_year_month, 0) AS pub_date_year_month,
        ts_arxiv_sections.introduction_text as introduction,
        ts_arxiv.orgs_ror, ts_arxiv.orgs_nk,
        ts_arxiv.hash
        FROM ts_arxiv LEFT JOIN ts_arxiv_sections
        ON ts_arxiv.id = ts_arxiv_sections.id
        WHERE ts_arxiv.{id_type} IN ('{"','".join([assert_id(id) for id in ids])}')
        """
    return sql, ()


# CREATE TABLE IF NOT EXISTS sc_query_cache (
#     id SERIAL PRIMARY KEY,
#     query TEXT NOT NULL,
#     result JSONB NOT NULL,
#     touched_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
# );

# CREATE UNIQUE INDEX IF NOT EXISTS idx_sc_query_cache_query ON sc_query_cache (query);
# CREATE INDEX IF NOT EXISTS idx_sc_query_cache_touched_at ON sc_query_cache (touched_at);


def pack_query_key(query: any) -> str:
    return f"CACHE_VERSION:{CACHE_VERSION} > {json.dumps(query).strip().lower()}"


def upsert_query_cache(query: any, result: any) -> tuple:
    sql = f"""INSERT INTO sc_query_cache (query, result, touched_at) VALUES (%s, %s::jsonb, NOW())
        ON CONFLICT (query) DO UPDATE SET result = EXCLUDED.result, touched_at = NOW()"""
    return sql, (pack_query_key(query), json.dumps(result))


def get_query_cache(query: any) -> tuple:
    sql = f"""SELECT result FROM sc_query_cache WHERE query = %s AND touched_at > NOW() - INTERVAL '1 week'"""
    return sql, (pack_query_key(query),)


def get_pub_date_score(pub_date_year_month):
    pub_date_year_month = pub_date_year_month or 0
    today = date.today()
    start_date = today - relativedelta(years=SCORING_YEAR_RANGE)
    min_pub_date = start_date.year * 100 + start_date.month
    max_pub_date = today.year * 100 + today.month
    return max(0, min(1,
                      (pub_date_year_month - min_pub_date) /
                      (max_pub_date - min_pub_date)
                      ))


def fusion_sort_key(
    result, title_bm25_weight=TITLE_BM25_WEIGHT,
    abstract_bm25_weight=ABSTRACT_BM25_WEIGHT,
    introduction_bm25_weight=INTRODUCTION_BM25_WEIGHT,
    abstract_vector_weight=ABSTRACT_VECTOR_WEIGHT,
    introduction_vector_weight=INTRODUCTION_VECTOR_WEIGHT,
    reference_weight=REFERENCE_WEIGHT,
    date_weight=DATE_WEIGHT
):
    title_bm25_score = result['title_bm25_score'] if result.get(
        'title_bm25_score') is not None else 0
    abstract_bm25_score = result['abstract_bm25_score'] if result.get(
        'abstract_bm25_score') is not None else 0
    introduction_bm25_score = result['introduction_bm25_score'] if result.get(
        'introduction_bm25_score') is not None else 0
    abstract_vector_distance = result['abstract_vector_distance'] if result.get(
        'abstract_vector_distance') is not None else MAX_DISTANCE
    introduction_vector_distance = result['introduction_vector_distance'] if result.get(
        'introduction_vector_distance') is not None else MAX_DISTANCE
    normalized_title_bm25_score = title_bm25_score / MAX_SCORE
    normalized_abstract_bm25_score = abstract_bm25_score / MAX_SCORE
    normalized_introduction_bm25_score = introduction_bm25_score / MAX_SCORE
    normalized_abstract_vector_distance = 1 - \
        (abstract_vector_distance / MAX_DISTANCE)
    normalized_introduction_vector_distance = 1 - \
        (introduction_vector_distance / MAX_DISTANCE)
    fusion_score = title_bm25_weight * normalized_title_bm25_score \
        + abstract_bm25_weight * normalized_abstract_bm25_score \
        + introduction_bm25_weight * normalized_introduction_bm25_score \
        + abstract_vector_weight * normalized_abstract_vector_distance \
        + introduction_vector_weight * normalized_introduction_vector_distance \
        + reference_weight * result['citation_score'] \
        + date_weight * result['date_score']
    return fusion_score


def query_orgs(ror_ids: list[str], nk_ids: list[str]) -> list:
    sql = f"""SELECT * FROM ts_arxiv_orgs
        WHERE rorid IN ('{"','".join(ror_ids)}')
        OR nkid IN ('{"','".join(nk_ids)}')"""
    return execute_query(sql, ())


async def get_paper_info_by_ids(
    ids: list, id_type: Literal["paper_id", "id", "hash"] = "id",
):
    sql, values = fetch_arxiv_paper_info(ids, id_type)
    res = execute_query(sql, values)
    org_ror_ids, org_nk_ids, org_ror_map, org_nk_map = set(), set(), {}, {}
    for r in res:
        r['categories'] = [r['categories']] if isinstance(
            r['categories'], str
        ) else r['categories']
        r['categories'] = [item for s in r['categories']
                           for item in s.split(' ')]
        r['introduction'] = r['introduction'] or ''
        for o in r['orgs_ror']:
            org_ror_ids.add(o)
        for o in r['orgs_nk']:
            org_nk_ids.add(o)
    orgs = query_orgs(list(org_ror_ids), list(org_nk_ids))
    for o in orgs:
        org_ror_map[o['rorid']] = o['name']
        org_nk_map[o['nkid']] = o['name']
    for r in res:
        mapped_orgs = []
        for o in r['orgs_ror']:
            if o in org_ror_map:
                mapped_orgs.append(org_ror_map[o])
        for o in r['orgs_nk']:
            if o in org_nk_map:
                mapped_orgs.append(org_nk_map[o])
        r['organizations'] = mapped_orgs
    return res


async def get_paper_info_by_id(
    id: str, id_type: Literal["paper_id", "id", "hash"] = "id",
):
    res = await get_paper_info_by_ids([id], id_type)
    return res[0] if res else None


def _format_arxiv_pub_date(pub_date_year_month: Optional[int]) -> str:
    if not pub_date_year_month:
        return "0000-00-00"
    try:
        digits = f"{int(pub_date_year_month):06d}"
        year = digits[:4]
        month = digits[4:6]
        return f"{year}-{month}-00"
    except Exception:
        return "0000-00-00"


def _build_s3_object_path(hash_value: str) -> str:
    if not hash_value or len(hash_value) < 4:
        return ""
    return f"{hash_value[:2]}/{hash_value[2:4]}/{hash_value}.md"


def _public_base_url() -> str:
    base = os.getenv('NEXT_PUBLIC_BASE_URL') or 'http://127.0.0.1:8080'
    return base.rstrip('/')


def pack_arxiv_meta(meta: dict) -> dict:
    hash_value = meta.get('hash') or ''
    paper_id = meta.get('paper_id') or ''
    url_source = f"https://arxiv.org/abs/{paper_id}" if paper_id else ''
    url_ii = f"https://commons.ii.inc/paper/{paper_id}" if paper_id else ''
    base_url = _public_base_url()
    url_markdown = f"{base_url}/api/arxiv/markdown/{hash_value}" if hash_value else ''
    return {
        'id': f'arxiv:hash:{hash_value}' if hash_value else '',
        'doi': meta.get('doi') or '',
        'title': meta.get('title') or '',
        'abstract': meta.get('abstract') or '',
        'introduction': meta.get('introduction') or '',
        'authors': meta.get('authors') or [],
        'organizations': meta.get('organizations') or [],
        'categories': meta.get('categories') or [],
        'pub_date': _format_arxiv_pub_date(meta.get('pub_date_year_month')),
        'journal': meta.get('journal_ref') or '',
        'license': meta.get('license') or '',
        'reference_count': meta.get('citation_count') or 0,
        'url_ii': url_ii,
        'url_source': url_source,
        'url_markdown': url_markdown,
        'extended': {
            'id_db': meta.get('id') or 0,
            'paperid': paper_id,
            'submitter': meta.get('submitter') or [],
            'report_no': meta.get('report_no') or '',
            'versions': meta.get('versions') or [],
            'url_pdf': meta.get('url') or '',
            'comments': meta.get('comments') or '',
        },
    }


async def get_arxiv_meta_by_paper_id_or_hash_v2(paper_id_or_hash: str):
    value, id_type = _parse_arxiv_identifier(paper_id_or_hash)
    raw = await get_paper_info_by_id(value, id_type=id_type)
    return pack_arxiv_meta(raw) if raw else None


class QueryConfigurationArxiv(BaseModel):
    refine_query: bool = True
    rerank: bool = True
    title_bm25_weight: float = TITLE_BM25_WEIGHT
    abstract_bm25_weight: float = ABSTRACT_BM25_WEIGHT
    abstract_vector_weight: float = ABSTRACT_VECTOR_WEIGHT
    introduction_bm25_weight: float = INTRODUCTION_BM25_WEIGHT
    introduction_vector_weight: float = INTRODUCTION_VECTOR_WEIGHT
    reference_weight: float = REFERENCE_WEIGHT
    date_weight: float = DATE_WEIGHT
    categories: Optional[list[str]] = None
    organizations: Optional[list[str]] = None
    date_range_start: int = MIN_DATE_RANGE
    date_range_end: int = MAX_DATE_RANGE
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
                "reference_weight": REFERENCE_WEIGHT,
                "date_weight": DATE_WEIGHT,
                "categories": ["cs.AI", "cs.LG"],
                "organizations": ["NVIDIA", "Google"],
                "date_range_start": 198905,
                "date_range_end": 198907,
                "refresh": False
            }
        }
    )


def pack_max_score(values):
    values = [value for value in values if isinstance(value, (int, float))]
    if not values:
        return "N/A"
    return f"{max(values):.4f}"


def fix_date_range(date_range) -> int:
    date_range = str(date_range)
    if len(date_range) == 8:
        date_range = date_range[:6]
    return int(date_range)


def pack_resp_for_agent(res):
    # agent_resp = '\n\n'.join([f"## {row['title']}\nAbstract: {row['abstract']}\nIntroduction: {row['introduction']}\nURL: {row['url']}" for row in m_res_final]) if m_res_final else 'No papers matched.'
    # print(agent_resp)
    # if agent_request:
    #     return agent_resp
    for i in range(len(res)):
        row = {}
        for key in res[i]:
            if key in ['paper_id', 'authors', 'url', 'abstract', 'categories', 'hash', 'citation_count', 'organizations']:
                row[key] = res[i][key]
        row['url'] = f"https://commons.ii.inc/paper/{res[i]['paper_id']}"
        row['cite_as_url'] = f"https://arxiv.org/abs/{res[i]['paper_id']}"
        res[i] = row
    return res


async def query_arxiv(topic, max_results=DEFAULT_RESULTS, config=QueryConfigurationArxiv(), agent_request=False):
    print("QUERY ARXIV: Input ================================================")
    print(topic, max_results, config)

    max_results = min(max_results, MAX_RESULTS)
    # If config is a dict, create a new QueryConfigurationArxiv object with dict values overriding defaults
    # Tips: if config is a dict, this may be a agent request
    if agent_request:
        print('🤖  Call from agent request.')
        config.rerank = False
        max_results = int(max_results * RERANK_FACTOR)
    # fix date range
    if config.date_range_start:
        config.date_range_start = fix_date_range(config.date_range_start)
    if config.date_range_end:
        config.date_range_end = fix_date_range(config.date_range_end)
    # Check query cache
    query_cache_key = {
        "dataset": "arxiv",
        "query": topic,
        "config": config.model_dump(),
    }
    # avoid refresh value in query cache key
    del query_cache_key['config']['refresh']
    if config.refresh:
        query_cache = None
        print(f"🔍 Skipping query cache: {query_cache_key}")
    else:
        cache_sql, cache_values = get_query_cache(query_cache_key)
        query_cache = execute_query(cache_sql, cache_values)
        if query_cache:
            print(f"🔍 Query cache hit: {query_cache_key}")
            return pack_resp_for_agent(query_cache[0]['result']) \
                if agent_request else query_cache[0]['result']
        else:
            print(f"🔍 Query cache miss: {query_cache_key}")

    m_res_final = []  # Initialize final results lists
    raw_res_final = []  # Intermediate data storage for search results

    tp_resp = None
    # if topic is parsed and ready
    if isinstance(topic, dict) and ('sentences' in topic or 'keywords' in topic):
        tp_resp = {
            "sentences": topic['sentences'] if 'sentences' in topic else [],
            "keywords": topic['keywords'] if 'keywords' in topic else []
        }
    # if topic is a wrong format
    if not isinstance(topic, str):
        topic = json.dumps(topic).replace('"', ' ').replace(
            '{', ' ').replace('}', ' ').strip()
    # if topic is not ready
    if not tp_resp:
        tp_resp = {"sentences": [topic], "keywords": [topic]}
        if config.refine_query:
            print("> Refining query...")
            try:
                refined_resp = await refine_query(topic)
                assert isinstance(
                    refined_resp, dict) and 'sentences' in refined_resp and 'keywords' in refined_resp
                tp_resp = refined_resp
            except Exception as e:
                print(f"Error refining query: {e}")
                print("Failed to refine query, using original topic.")

    tp_resp["sentences"] = tp_resp["sentences"][:MAX_SUBQUERY_COUNT]
    tp_resp["keywords"] = tp_resp["keywords"][:MAX_SUBQUERY_COUNT]
    print('Parsed query: ', tp_resp)

    tasks_to_run = []
    search_filter_args = {
        "categories": config.categories,
        "organizations": config.organizations,
        "date_range_start": config.date_range_start,
        "date_range_end": config.date_range_end
    }

    if config.title_bm25_weight > 0 and tp_resp['keywords'] or \
            (not tp_resp['keywords'] and not tp_resp['sentences']):
        # fixed topic for empty topic query
        search_topic = tp_resp if tp_resp['keywords'] else {"keywords": ['']}
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            search_topic, template_bm25_search_ts_arxiv_title,
            ARXIV_TABLE_NAME, is_arxiv=True, ext_args=search_filter_args
        )))
    if config.abstract_bm25_weight > 0 and tp_resp['keywords']:
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp, template_bm25_search_ts_arxiv_abstract,
            ARXIV_TABLE_NAME, is_arxiv=True, ext_args=search_filter_args
        )))
    if config.introduction_bm25_weight > 0 and tp_resp['keywords']:
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp, template_bm25_search_ts_arxiv_introduction,
            ARXIV_SECTION_TABLE_NAME, is_arxiv=True, ext_args=search_filter_args
        )))
    if config.abstract_vector_weight > 0 and tp_resp['sentences']:
        tasks_to_run.append(asyncio.create_task(_perform_embedding_search(
            tp_resp, template_vector_search_ts_arxiv_abstract,
            ARXIV_ABSTRACT_EMBED_TABLE_NAME, is_arxiv=True,
            ext_args=search_filter_args
        )))
    if config.introduction_vector_weight > 0 and tp_resp['sentences']:
        tasks_to_run.append(asyncio.create_task(_perform_embedding_search(
            tp_resp, template_vector_search_ts_arxiv_introduction,
            ARXIV_SECTION_EMBED_TABLE_NAME, is_arxiv=True,
            ext_args=search_filter_args
        )))

    if tasks_to_run:
        all_task_results = await asyncio.gather(*tasks_to_run)
        for rs in all_task_results:
            raw_res_final.extend(rs)

    # Merge RAW results
    print("> Merge RAW results...")
    merged_text_results = {}
    for row in raw_res_final:
        id = row['id']
        row = {
            'title_bm25_score': 0,
            'abstract_bm25_score': 0,
            'introduction_bm25_score': 0,
            'abstract_vector_distance': MAX_DISTANCE,
            'abstract_vector_similarity': 0,
            'introduction_vector_distance': MAX_DISTANCE,
            'introduction_vector_similarity': 0,
            **row,
        }
        if id not in merged_text_results:
            merged_text_results[id] = row
        else:
            merged_text_results[id] = {
                **row,
                'title_bm25_score': min(MAX_SCORE, max(
                    merged_text_results[id]['title_bm25_score'],
                    row['title_bm25_score']
                )),
                'abstract_bm25_score': min(MAX_SCORE, max(
                    merged_text_results[id]['abstract_bm25_score'],
                    row['abstract_bm25_score']
                )),
                'introduction_bm25_score': min(MAX_SCORE, max(
                    merged_text_results[id]['introduction_bm25_score'],
                    row['introduction_bm25_score']
                )),
                'abstract_vector_distance': min(
                    merged_text_results[id]['abstract_vector_distance'],
                    row['abstract_vector_distance']
                ),
                'abstract_vector_similarity': max(
                    merged_text_results[id]['abstract_vector_similarity'],
                    row['abstract_vector_similarity']
                ),
                'introduction_vector_distance': min(
                    merged_text_results[id]['introduction_vector_distance'],
                    row['introduction_vector_distance']
                ),
                'introduction_vector_similarity': max(
                    merged_text_results[id]['introduction_vector_similarity'],
                    row['introduction_vector_similarity']
                ),
            }

    if merged_text_results.values():
        print("> Get sorting meta...")
        sql, values = get_sorting_meta(
            [row['id'] for row in merged_text_results.values()]
        )
        filtered_res = execute_query(sql, values)
        filtered_map = {row['id']: row for row in filtered_res}
        new_merged_text_results = {}
        for key in merged_text_results:
            if key in filtered_map:
                new_merged_text_results[key] = {
                    **merged_text_results[key], **filtered_map[key]}
        merged_text_results = new_merged_text_results

    m_res_intermediate = merged_text_results.values()
    if m_res_intermediate:
        print("> Fuse Score...")
        for row in m_res_intermediate:
            row['citation_score'] = min(
                1, (row['citation_count'] or 0) / MAX_CITATION_COUNT)
            row['date_score'] = get_pub_date_score(row['pub_date_year_month'])
            row['fusion_score'] = fusion_sort_key(
                row, title_bm25_weight=config.title_bm25_weight,
                abstract_bm25_weight=config.abstract_bm25_weight,
                introduction_bm25_weight=config.introduction_bm25_weight,
                abstract_vector_weight=config.abstract_vector_weight,
                introduction_vector_weight=config.introduction_vector_weight,
                reference_weight=config.reference_weight,
                date_weight=config.date_weight
            )
        # Pre-sort by fusion score
        m_res_intermediate = sorted(
            m_res_intermediate, key=lambda x: x['fusion_score'], reverse=True
        )
        m_res_intermediate = m_res_intermediate[:min(
            MAX_RERANK_INPUT_LEN, int(max_results * RERANK_FACTOR))]
        print("> Enrich results...")
        papers_res = await get_paper_info_by_ids([
            row['id'] for row in m_res_intermediate
        ])
        papers_map = {row['id']: row for row in papers_res}
        for row in m_res_intermediate:
            row.update(papers_map[row['id']])

    # Rerank
    rerank_success = False
    if config.rerank and len(m_res_intermediate) > 1:
        print("> Reranking...")
        print("> Input size: ", len(m_res_intermediate))
        try:
            scores = await rerank(topic, ['\n'.join([
                f"Title: {row['title']}",
                f"Abstract: {row['abstract'][:1024]}",
                f"Introduction: {row['introduction'][:1024]}"
            ]) for row in m_res_intermediate])
            for i in range(len(m_res_intermediate)):
                m_res_intermediate[i]['rank_score'] = scores[i]
            rerank_success = True
        except Exception as e:
            print(f"Error: {e}")
    if not rerank_success:
        for i in range(len(m_res_intermediate)):
            m_res_intermediate[i]['rank_score'] = m_res_intermediate[i]['fusion_score']
    m_res_final = sorted(m_res_intermediate,
                         key=lambda x: x['rank_score'], reverse=True)
    m_res_final = m_res_final[:max_results]

    if m_res_final:
        print("Final Results:")
        print(f"{'ID':<8}   {'Vector':<8}   {'BM25':<8}   {'CIT':<8}   {'Date':<8}   {'Fusion':<8}   {'Rank':<8}   {'Title':<30}   {'URL':<40}   {'Text':<47}")
        print("-" * 200)
        for row in m_res_final:
            distance = pack_max_score((
                row['abstract_vector_distance'],
                row['introduction_vector_distance']
            ))
            bm25_score = pack_max_score((
                row['title_bm25_score'],
                row['abstract_bm25_score'],
                row['introduction_bm25_score']
            ))
            citation_score = pack_max_score((row['citation_score'],))
            date_score = pack_max_score((row['date_score'],))
            fusion_score = pack_max_score((row['fusion_score'],))
            rank_score = pack_max_score((row['rank_score'],))
            title = f"{row['title'][:27]}..." if len(
                row['title']) >= 30 else row['title']
            url = f"{row['url'][:37]}..." if len(
                row['url']) >= 40 else row['url']
            text = '\n'.join(
                [row['abstract'], row['introduction']]).replace('\n', ' ')
            start = max(0, (len(text) - 47) // 2)
            text_display = f"...{text[start:start + 47 - 6]}..." if len(
                text) > 47 else text
            print(
                f"{row['id']:<8}   {distance:<8}   {bm25_score:<8}   {citation_score:<8}   {date_score:<8}   {fusion_score:<8}   {rank_score:<8}   {title:<30}   {url:<40}   {text_display:<50}")
        # Clean up
        for row in m_res_final:
            del row['id']

        # Update query cache
        print("🔍 Update query cache for: ", query_cache_key)
        cache_sql, cache_values = upsert_query_cache(
            query_cache_key, m_res_final)
        try:
            execute_query(cache_sql, cache_values)
        except Exception as e:
            print(f"Error: {e}")
    else:  # No text results from fusion
        m_res_final = []

    if agent_request:
        m_res_final = pack_resp_for_agent(m_res_final)

    return m_res_final


async def check_paper_cache(hash: str) -> str:
    paper_tar_url = f"{os.getenv('S3_ROOT')}/{hash[0:2]}/{hash[2:4]}/{hash}.md"
    print(f"🔍 Checking: {paper_tar_url}")
    return paper_tar_url if await url_exists(paper_tar_url) else None


async def get_arxiv_meta_by_paper_id_or_hash(paper_id_or_hash: str):
    """
    Get an arXiv paper metadata by its ID or hash.
    """
    res = await get_paper_info_by_id(paper_id_or_hash, id_type="hash" if len(
        paper_id_or_hash
    ) >= 16 else "paper_id")
    return res


async def get_arxiv_markdown_by_paper_id_or_hash(
    paper_id_or_hash: str, force_fetch=False
):
    """
    Get an arXiv paper markdown by its ID or hash.
    """
    res = await get_arxiv_meta_by_paper_id_or_hash(paper_id_or_hash)
    if not res:
        return None, None
    try:
        url = await check_paper_cache(res['hash'])
        if url:
            if force_fetch:
                file = await download(url)
                if file:
                    print('arXiv MD => Downloaded from cache:', url)
                    return None, file
            print('arXiv MD => Use url redirect:', url)
            return url, None
    except Exception as e:
        print('⚠️', e)
    print('arXiv MD => Generating on the fly...')
    return None, '\n\n'.join([
        f"# {res['title']}",
        f"## Abstract\n{res['abstract']}",
        f"## Introduction\n{res['introduction']}",
    ])


async def fetch_arxiv_markdown_by_paper_id_or_hash_for_analysis(
    paper_id_or_hash: str
):
    """Fetch markdown for a given arXiv paper.

    Note:
        When users only need to view Markdown without analysis, DO NOT use this tool, using `fetch_arxiv_markdown_by_paper_id_or_hash_for_view` to obtain a placeholder and let subsequent post-processing expand the placeholder into the original Markdown text, simply return the placeholder in these cases.
        ONLY use this tool when you need to analyze the Markdown content.

    Args:
        paper_id_or_hash: The arXiv identifier or internal hash that locates the
            stored markdown.

    Returns:
        The markdown content for the paper.
    """
    return (await get_arxiv_markdown_by_paper_id_or_hash(
        paper_id_or_hash, force_fetch=True
    ))[1]


async def fetch_arxiv_markdown_by_paper_id_or_hash_for_view(
    paper_id_or_hash: str,
):
    """Fetch markdown placeholder for a given arXiv paper.

    Note:
        When users only need to view Markdown without analysis, using this tool to obtain a placeholder is appropriate. Subsequent post-processing will then expand the placeholder into the original Markdown text. Simply return the placeholder in these cases. Notify the user that the article content cannot be retrieved when this function returns None.

    Args:
        paper_id_or_hash: The arXiv identifier or internal hash that locates the
            stored markdown.

    Returns:
        The markdown content placeholder for the paper.
    """
    res = await get_arxiv_meta_by_paper_id_or_hash(paper_id_or_hash)
    return f'ARXIV_MARKDOWN: {paper_id_or_hash}' if res else None


def expand_markdown_placeholders(text: str) -> str:
    """Expand arXiv markdown placeholders in the text.

    To access the original content, use the `fetch_arxiv_markdown_by_paper_id_or_hash_for_analysis` func.

    ARXIV_MARKDOWN: [md5|sha256|sha1|uuid] --> expands to the actual markdown content.

    Example:
        r".*ARXIV_MARKDOWN: abcd1234efgh5678ijkl9012mnop3456[\\s|\\n].*"
        r".*[paper_markdown].*"
    """
    if 'ARXIV_MARKDOWN:' not in text:
        return text

    matches = list(_ARXIV_MARKDOWN_PATTERN.finditer(text))
    if not matches:
        return text

    # Preserve order without duplicates
    placeholder_ids: list[str] = []
    for match in matches:
        pid = match.group(1).strip()
        if pid and pid not in placeholder_ids:
            placeholder_ids.append(pid)

    async def _fetch_markdown(paper_id: str) -> Optional[str]:
        try:
            return await fetch_arxiv_markdown_by_paper_id_or_hash_for_analysis(
                paper_id
            )
        except Exception as exc:
            print(f'⚠️ Failed to fetch ARXIV markdown for {paper_id}: {exc}')
            return None

    async def _fetch_all() -> Optional[dict[str, str]]:
        expanded: dict[str, str] = {}
        for pid in placeholder_ids:
            content = await _fetch_markdown(pid)
            print(
                f'ℹ️ Expanded ARXIV markdown for {pid}:', 'Success' if content else 'Failed')
            if not content:
                return None
            expanded[pid] = content
        return expanded

    def _run_fetch() -> Optional[dict[str, str]]:
        try:
            return asyncio.run(_fetch_all())
        except Exception as exc:
            print(f'⚠️ Failed to expand ARXIV markdown placeholders: {exc}')
            return None

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        expanded_markdown = _run_fetch()
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            expanded_markdown = executor.submit(_run_fetch).result()

    if not expanded_markdown:
        return _MARKDOWN_EXPAND_ERROR

    def replace(match: re.Match) -> str:
        pid = match.group(1).strip()
        return expanded_markdown.get(pid, _MARKDOWN_EXPAND_ERROR)

    expanded_text = _ARXIV_MARKDOWN_PATTERN.sub(replace, text)
    if _MARKDOWN_EXPAND_ERROR in expanded_text:
        return _MARKDOWN_EXPAND_ERROR
    return expanded_text


async def handle_data_input(input_data: dict):
    method = input_data.get('method')
    if not method:
        return [{"data": {"error": "Missing required field: method"}, "kind": "data"}]
    params = input_data.get('params', {})
    if not isinstance(params, dict):
        return [{"data": {"error": "Field 'params' must be a dictionary"}, "kind": "data"}]
    try:
        if method == 'query_arxiv_papers':
            topic = params.get('topic', '').strip()
            if not topic:
                return [{"data": {"error": "Missing required field in params: topic"}, "kind": "data"}]
            try:
                max_results = int(params.get('max_results', MAX_RESULTS))
            except (ValueError, TypeError):
                return [{"data": {"error": "Parameter 'max_results' must be an integer"}, "kind": "data"}]
            # Make sure your function accepts this
            result = await query_arxiv(topic, max_results=max_results)
            return [{"data": {"papers": result}, "kind": "data"}]
        elif method == 'get_arxiv_paper_meta':
            paper_id = params.get('paper_id', '').strip()
            if not paper_id:
                return [{"data": {"error": "Missing required field in params: paper_id"}, "kind": "data"}]
            result = await get_arxiv_meta_by_paper_id_or_hash(paper_id)
            return [{
                "data": {"paper_metadata": result} if result else {"error": f"Paper not found: {paper_id}"},
                "kind": "data"
            }]
        elif method == 'get_arxiv_paper_markdown':
            paper_id = params.get('paper_id', '').strip()
            paper_hash = params.get('paper_hash', '').strip()
            id = paper_id or paper_hash
            if not id:
                return [{"data": {"error": "Missing required field in params: paper_id or paper_hash"}, "kind": "data"}]
            result = await fetch_arxiv_markdown_by_paper_id_or_hash_for_view(id)
            return [{
                "data": {"paper_markdown": result} if result else {"error": f"Paper not found: {id}"},
                "kind": "data"
            }]
        else:
            return [{"data": {"error": f"Unknown method: {method}"}, "kind": "data"}]
    except Exception as e:
        return [{"data": {"error": f"Execution failed: {str(e)}"}, "kind": "data"}]


async def handle_llm_input(
    input_data: str,
    streaming: bool = False,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    """Handle LLM input with optional streaming support

    Args:
        input_data: Input prompt
        streaming: If True, use streaming mode. If False, use non-streaming mode.
        session_id: Session ID for maintaining conversation history

    Returns:
        If streaming=False: List of response messages
        If streaming=True: AsyncGenerator yielding streaming chunks
    """
    if streaming:
        return handle_llm_input_stream(input_data, session_id, gemini_token=gemini_token)
    else:
        # Use chat.send_message for non-streaming mode
        try:
            # print('🤖 SYNC Debug =================================', response)
            text = send_sync(
                session_id,
                input_data,
                get_system_instruction(),
                gemini_token=gemini_token,
            )

            if text:
                return [{"text": expand_markdown_placeholders(text), "kind": "text"}]

            # Note: tool call results are embedded in response.history; keep simple text for now
            return [{"text": 'Something went wrong. Please try again.', "kind": "text"}]
        except Exception as e:
            print(f'Error in handle_llm_input: {e}')
            return [{"text": f'Error: {str(e)}', "kind": "text"}]


async def handle_llm_input_stream(
    input_data: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    """Handle LLM input with streaming support using chat.send_message_stream"""
    try:
        # Stream text chunks from the LLM
        for chunk in send(
            session_id,
            input_data,
            get_system_instruction(),
            gemini_token=gemini_token,
            template_expender=expand_markdown_placeholders,
        ):
            # print('🤖 STREAM Debug ==================================', chunk)
            if chunk:
                yield chunk
        # Send empty string to signal completion
        yield ''
    except Exception as e:
        print(f'❌ Error in handle_llm_input_stream: {e}')
        yield f'Error: {str(e)}'


async def process_text_sync(
    input_text: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
) -> list:
    """Process text input in non-streaming mode and return list payload."""
    return await handle_llm_input(
        input_text,
        streaming=False,
        session_id=session_id,
        gemini_token=gemini_token,
    )


async def process_data_sync(input_data) -> list:
    """Process data input in non-streaming mode and return list payload."""
    return await handle_data_input(input_data)


def iter_text_stream(
    input_text: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    """Return async iterator over streaming chunks for text input."""
    return handle_llm_input_stream(input_text, session_id, gemini_token=gemini_token)


# --8<-- [start:ArxivAgent]
class ArxivAgent:
    """arXiv Agent."""

    async def invoke(self, context: RequestContext):
        (
            input_text,
            input_data,
            is_streaming,
            session_id,
            gemini_token,
        ) = parse_request(context)

        if input_data is not None:
            # Data requests are always non-streaming
            result = await process_data_sync(input_data)
            yield result
            return

        if input_text is not None:
            if is_streaming:
                # Use streaming mode for text requests when client requests it
                async for chunk in iter_text_stream(
                    input_text,
                    session_id,
                    gemini_token=gemini_token,
                ):
                    yield chunk
            else:
                # Use non-streaming mode for text requests when client doesn't request streaming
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
# --8<-- [end:ArxivAgent]


# --8<-- [start:ArxivAgentExecutor_init]
class ArxivAgentExecutor(AgentExecutor):
    """arXiv AgentExecutor."""

    def __init__(self):
        self.agent = ArxivAgent()

    # --8<-- [end:ArxivAgentExecutor_init]
    # --8<-- [start:ArxivAgentExecutor_execute]
    async def execute(
        self,
        context: RequestContext,
        event_queue: EventQueue,
    ) -> None:
        streamed = False
        buffered_payload = None
        task_id = context.task_id
        context_id = context.context_id
        stream_message_id = str(uuid4())
        accumulated_text = ""

        async for chunk in self.agent.invoke(context):
            if isinstance(chunk, list):
                # Non-streaming payload (data or text packaged in list form)
                buffered_payload = chunk
                continue

            if chunk is None:
                continue

            chunk_text = chunk if isinstance(chunk, str) else str(chunk)
            if not chunk_text:
                continue

            if task_id is None:
                raise ValueError('Streaming execution requires a task_id')
            if context_id is None:
                raise ValueError('Streaming execution requires a context_id')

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
                text_value = entry.get('text')
                if text_value:
                    text_segments.append(text_value)
                    continue
                data_value = entry.get('data')
                if data_value is not None:
                    text_segments.append(json.dumps(data_value))
                    continue
            elif isinstance(entry, str):
                text_segments.append(entry)
            else:
                text_segments.append(str(entry))

        combined_text = ''.join(text_segments)
        if not combined_text and buffered_payload:
            # Preserve previous behaviour of returning at least an empty message
            combined_text = ''

        part = Part(root=TextPart(kind='text', text=combined_text))
        message = new_agent_parts_message([part])
        await event_queue.enqueue_event(message)
    # --8<-- [end:ArxivAgentExecutor_execute]

    # --8<-- [start:ArxivAgentExecutor_cancel]
    async def cancel(
        self, context: RequestContext, event_queue: EventQueue
    ) -> None:
        raise Exception('cancel not supported')
    # --8<-- [end:ArxivAgentExecutor_cancel]


async def query_arxiv_tool(
        topic_descriptions: Optional[list[str]] = None,
        topic_keywords: Optional[list[str]] = None,
        max_results: int = MAX_RESULTS,
        title_bm25_weight: float = TITLE_BM25_WEIGHT,
        abstract_bm25_weight: float = ABSTRACT_BM25_WEIGHT,
        introduction_bm25_weight: float = INTRODUCTION_BM25_WEIGHT,
        abstract_vector_weight: float = ABSTRACT_VECTOR_WEIGHT,
        introduction_vector_weight: float = INTRODUCTION_VECTOR_WEIGHT,
        reference_weight: float = REFERENCE_WEIGHT,
        date_weight: float = DATE_WEIGHT,
        categories: Optional[list[str]] = None,
        organizations: Optional[list[str]] = None,
        date_range_start: int = MIN_DATE_RANGE,
        date_range_end: int = MAX_DATE_RANGE):
    f"""
Query arXiv papers by related `topic_descriptions` and `topic_keywords` or just filter by other conditions.

This function will use embedding vector to match the `topic_descriptions`.
This function will use BM25 to match the `topic_keywords`.

Generate a list of short `topic_descriptions` and `topic_keywords` based on user queries. These short descriptions help describe and expand the user's question and will be used as sources for embedding to assist AI models in retrieving relevant documents from the knowledge base via semantic vector RAG. The keyword list will be used for BM25 searches to find related documents in the BM25 index of the knowledge base. Only need to provide relevant outputs based on your understanding, without reviewing the topic itself, and maximize your efforts to help users with information extraction. You might need to think divergently and provide some potential keywords and phrases to enrich the content needed to answer this question as thoroughly as possible. Short descriptions and keywords are ranked by thematic relevance, with more relevant or important ones listed first. Return the most important 3 description items and 3 keywords in English. For searching specific concept topics or exclusive professional terms, keywords with a higher bm25_weight are more effective. However, for knowledge points requiring descriptive statements or semantic explanations, descriptions with a higher vector weight are more useful. You should choose, adjust, and mix search parameters based on the specific situation. When users do not have a specific search topic but possess other search conditions such as dates, categories, or organizations etc., you can set both lists to empty arrays. This allows filtering papers based only on these alternative conditions.

Some of the arXiv categories can be used, be sure to use the `categorie id` (like `cs.AI`) in the `categories` field, NOT the `categorie name` (like `Artificial Intelligence`):

{{
    "Computer Science": {{
        "cs.AI": "Artificial Intelligence",
        "cs.AR": "Hardware Architecture",
        "cs.CC": "Computational Complexity",
        "cs.CE": "Computational Engineering, Finance, and Science",
        "cs.CG": "Computational Geometry",
        "cs.CL": "Computation and Language",
        "cs.CR": "Cryptography and Security",
        "cs.CV": "Computer Vision and Pattern Recognition",
        "cs.CY": "Computers and Society",
        "cs.DB": "Databases",
        "cs.DC": "Distributed, Parallel, and Cluster Computing",
        "cs.DL": "Digital Libraries",
        "cs.DM": "Discrete Mathematics",
        "cs.DS": "Data Structures and Algorithms",
        "cs.ET": "Emerging Technologies",
        "cs.FL": "Formal Languages and Automata Theory",
        "cs.GL": "General Literature",
        "cs.GR": "Graphics",
        "cs.GT": "Computer Science and Game Theory",
        "cs.HC": "Human-Computer Interaction",
        "cs.IR": "Information Retrieval",
        "cs.IT": "Information Theory",
        "cs.LG": "Machine Learning",
        "cs.LO": "Logic in Computer Science",
        "cs.MA": "Multiagent Systems",
        "cs.MM": "Multimedia",
        "cs.MS": "Mathematical Software",
        "cs.NA": "Numerical Analysis (alias of math.NA)",
        "cs.NE": "Neural and Evolutionary Computing",
        "cs.NI": "Networking and Internet Architecture",
        "cs.OH": "Other Computer Science",
        "cs.OS": "Operating Systems",
        "cs.PF": "Performance",
        "cs.PL": "Programming Languages",
        "cs.RO": "Robotics",
        "cs.SC": "Symbolic Computation",
        "cs.SD": "Sound",
        "cs.SE": "Software Engineering",
        "cs.SI": "Social and Information Networks",
        "cs.SY": "Systems and Control (alias of eess.SY)"
    }},
    "Economics": {{
        "econ.EM": "Econometrics",
        "econ.GN": "General Economics",
        "econ.TH": "Theoretical Economics"
    }},
    "Electrical Engineering and Systems Science": {{
        "eess.AS": "Audio and Speech Processing",
        "eess.IV": "Image and Video Processing",
        "eess.SP": "Signal Processing",
        "eess.SY": "Systems and Control"
    }},
    "Mathematics": {{
        "math.AC": "Commutative Algebra",
        "math.AG": "Algebraic Geometry",
        "math.AP": "Analysis of PDEs",
        "math.AT": "Algebraic Topology",
        "math.CA": "Classical Analysis and ODEs",
        "math.CO": "Combinatorics",
        "math.CT": "Category Theory",
        "math.CV": "Complex Variables",
        "math.DG": "Differential Geometry",
        "math.DS": "Dynamical Systems",
        "math.FA": "Functional Analysis",
        "math.GM": "General Mathematics",
        "math.GN": "General Topology",
        "math.GR": "Group Theory",
        "math.GT": "Geometric Topology",
        "math.HO": "History and Overview",
        "math.IT": "Information Theory (alias of cs.IT)",
        "math.KT": "K-Theory and Homology",
        "math.LO": "Logic",
        "math.MG": "Metric Geometry",
        "math.MP": "Mathematical Physics (alias of math-ph)",
        "math.NA": "Numerical Analysis",
        "math.NT": "Number Theory",
        "math.OA": "Operator Algebras",
        "math.OC": "Optimization and Control",
        "math.PR": "Probability",
        "math.QA": "Quantum Algebra",
        "math.RA": "Rings and Algebras",
        "math.RT": "Representation Theory",
        "math.SG": "Symplectic Geometry",
        "math.SP": "Spectral Theory",
        "math.ST": "Statistics Theory"
    }},
    "Physics - Astrophysics": {{
        "astro-ph.CO": "Cosmology and Nongalactic Astrophysics",
        "astro-ph.EP": "Earth and Planetary Astrophysics",
        "astro-ph.GA": "Astrophysics of Galaxies",
        "astro-ph.HE": "High Energy Astrophysical Phenomena",
        "astro-ph.IM": "Instrumentation and Methods for Astrophysics",
        "astro-ph.SR": "Solar and Stellar Astrophysics"
    }},
    "Physics - Condensed Matter": {{
        "cond-mat.dis-nn": "Disordered Systems and Neural Networks",
        "cond-mat.mes-hall": "Mesoscale and Nanoscale Physics",
        "cond-mat.mtrl-sci": "Materials Science",
        "cond-mat.other": "Other Condensed Matter",
        "cond-mat.quant-gas": "Quantum Gases",
        "cond-mat.soft": "Soft Condensed Matter",
        "cond-mat.stat-mech": "Statistical Mechanics",
        "cond-mat.str-el": "Strongly Correlated Electrons",
        "cond-mat.supr-con": "Superconductivity"
    }},
    "Physics - Other": {{
        "gr-qc": "General Relativity and Quantum Cosmology",
        "hep-ex": "High Energy Physics - Experiment",
        "hep-lat": "High Energy Physics - Lattice",
        "hep-ph": "High Energy Physics - Phenomenology",
        "hep-th": "High Energy Physics - Theory",
        "math-ph": "Mathematical Physics",
        "nlin.AO": "Adaptation and Self-Organizing Systems",
        "nlin.CD": "Chaotic Dynamics",
        "nlin.CG": "Cellular Automata and Lattice Gases",
        "nlin.PS": "Pattern Formation and Solitons",
        "nlin.SI": "Exactly Solvable and Integrable Systems",
        "nucl-ex": "Nuclear Experiment",
        "nucl-th": "Nuclear Theory",
        "physics.acc-ph": "Accelerator Physics",
        "physics.ao-ph": "Atmospheric and Oceanic Physics",
        "physics.app-ph": "Applied Physics",
        "physics.atm-clus": "Atomic and Molecular Clusters",
        "physics.atom-ph": "Atomic Physics",
        "physics.bio-ph": "Biological Physics",
        "physics.chem-ph": "Chemical Physics",
        "physics.class-ph": "Classical Physics",
        "physics.comp-ph": "Computational Physics",
        "physics.data-an": "Data Analysis, Statistics and Probability",
        "physics.ed-ph": "Physics Education",
        "physics.flu-dyn": "Fluid Dynamics",
        "physics.gen-ph": "General Physics",
        "physics.geo-ph": "Geophysics",
        "physics.hist-ph": "History and Philosophy of Physics",
        "physics.ins-det": "Instrumentation and Detectors",
        "physics.med-ph": "Medical Physics",
        "physics.optics": "Optics",
        "physics.plasm-ph": "Plasma Physics",
        "physics.pop-ph": "Popular Physics",
        "physics.soc-ph": "Physics and Society",
        "physics.space-ph": "Space Physics",
        "quant-ph": "Quantum Physics"
    }},
    "Quantitative Biology": {{
        "q-bio.BM": "Biomolecules",
        "q-bio.CB": "Cell Behavior",
        "q-bio.GN": "Genomics",
        "q-bio.MN": "Molecular Networks",
        "q-bio.NC": "Neurons and Cognition",
        "q-bio.OT": "Other Quantitative Biology",
        "q-bio.PE": "Populations and Evolution",
        "q-bio.QM": "Quantitative Methods",
        "q-bio.SC": "Subcellular Processes",
        "q-bio.TO": "Tissues and Organs"
    }},
    "Quantitative Finance": {{
        "q-fin.CP": "Computational Finance",
        "q-fin.EC": "Economics (alias of econ.GN)",
        "q-fin.GN": "General Finance",
        "q-fin.MF": "Mathematical Finance",
        "q-fin.PM": "Portfolio Management",
        "q-fin.PR": "Pricing of Securities",
        "q-fin.RM": "Risk Management",
        "q-fin.ST": "Statistical Finance",
        "q-fin.TR": "Trading and Market Microstructure"
    }},
    "Statistics": {{
        "stat.AP": "Applications",
        "stat.CO": "Computation",
        "stat.ME": "Methodology",
        "stat.ML": "Machine Learning",
        "stat.OT": "Other Statistics",
        "stat.TH": "Statistics Theory (alias of math.ST)"
    }}
}}

Args:
    - topic_descriptions: List, items is string, descriptions to describe the search topic (e.g., ["machine learning", "CUDA programming"]), maximum is 3.
    - topic_keywords: List, items is string, keywords related to the search topic (e.g., ["ai", "CUDA"]), maximum is 3.
    - max_results: Integer, maximum number of results to return (default: {DEFAULT_RESULTS}, max: {MAX_RESULTS}).
    - title_bm25_weight: Float, weight for title BM25 scoring (default: 0.2, maximum is 1, use 0 to disable this source).
    - abstract_bm25_weight: Float, weight for abstract BM25 scoring (default: 0.1, maximum is 1, use 0 to disable this source).
    - introduction_bm25_weight: Float, weight for introduction BM25 scoring (default: 0.1, maximum is 1, use 0 to disable this source).
    - abstract_vector_weight: Float, weight for abstract vector scoring (default: 0.2, maximum is 1, use 0 to disable this source).
    - introduction_vector_weight: Float, weight for introduction vector scoring (default: 0.2, maximum is 1, use 0 to disable this source).
    - reference_weight: Float, weight for citation count scoring, higher citation count has higher score (default: 0.1, maximum is 1).
    - date_weight: Float, weight for publication date scoring, latest papers have higher score (default: 0.1, maximum is 1).
    - categories: List, items is string, categories to filter, e.g. ["cs.AI", "cs.LG"] (default is `null` means no category filter).
    - organizations: List, items is string, organizations to filter, e.g. ["NVIDIA", "Google"] (default is `null` means no organization filter).
    - date_range_start: The start year and month (in format YYYYMM) to filter the results, default is `null` means no filter, default is no filter.
    - date_range_end: The end year and month (in format YYYYMM) to filter the results, default is `null` means no filter, default is no filter.

Tip:
    - You DO NOT need to use all the index sources (title_bm25_weight, abstract_bm25_weight, introduction_bm25_weight, abstract_vector_weight, introduction_vector_weight), you can use some of them or all of them. Try your best to help users with information extraction.
    - You DO NOT need to use all parameters and filters, you can use some of them or all of them. Try your best to help users find the most relevant papers.
    - When filtering for organizations, omitting terms like `university`, `college`, `school` etc and focusing on the core institution name can improve the accuracy of search results whenever possible.
    - When a user requests sorting, various `weights` can be applied to influence the sorting outcome.

Returns:
    List, items is dictionary, paper metadata.

Example 1:
    - topic_descriptions: ["CUDA is a parallel computing platform and programming model created by NVIDIA."]
    - topic_keywords: ["CUDA", "NVIDIA", "GPU"]
    - max_results: {DEFAULT_RESULTS}
    - title_bm25_weight: 0.2
    - abstract_bm25_weight: 0.1
    - introduction_bm25_weight: 0.1
    - abstract_vector_weight: 0.3
    - introduction_vector_weight: 0.3

Example 2:
    - topic_descriptions: []
    - topic_keywords: ["CUDA", "GPU", "Parallel Computing"]
    - max_results: {DEFAULT_RESULTS}
    - title_bm25_weight: 0.8
    - abstract_bm25_weight: 0.1
    - introduction_bm25_weight: 0.1
    - organizations: ["OpenAI"]
    """

    # Create config object
    config = QueryConfigurationArxiv(
        refine_query=False,
        title_bm25_weight=title_bm25_weight,
        abstract_bm25_weight=abstract_bm25_weight,
        introduction_bm25_weight=introduction_bm25_weight,
        abstract_vector_weight=abstract_vector_weight,
        introduction_vector_weight=introduction_vector_weight,
        reference_weight=reference_weight,
        date_weight=date_weight,
        categories=categories,
        organizations=organizations,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
    )

    # Run the async function
    try:
        return await query_arxiv({
            "sentences": topic_descriptions if topic_descriptions else [],
            "keywords": topic_keywords if topic_keywords else []
        }, max_results=max_results, config=config, agent_request=True)
    except Exception as e:
        import traceback
        print(f"⚠️  Error querying arXiv: {e}")
        print(f"Error type: {type(e).__name__}")
        print(f"Traceback: {traceback.format_exc()}")
        return []


register_tool(query_arxiv_tool)
register_tool(get_arxiv_meta_by_paper_id_or_hash)
register_tool(fetch_arxiv_markdown_by_paper_id_or_hash_for_view)
register_tool(fetch_arxiv_markdown_by_paper_id_or_hash_for_analysis)


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    asyncio.run(query_arxiv_tool("CUDA", organizations=["NVIDIA"]))


__all__ = [
    "ARXIV_TABLE_NAME",
    "ARXIV_ABSTRACT_EMBED_TABLE_NAME",
    "ARXIV_SECTION_TABLE_NAME",
    "ARXIV_SECTION_EMBED_TABLE_NAME",
    "DEFAULT_DATE_RANGE_START",
    "DEFAULT_DATE_RANGE_END",
    "MAX_CITATION_COUNT",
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
    "REFERENCE_WEIGHT",
    "DATE_WEIGHT",
    "query_arxiv",
    "QueryConfigurationArxiv",
    "get_arxiv_meta_by_paper_id_or_hash",
    "get_arxiv_markdown_by_paper_id_or_hash",
    "fetch_arxiv_markdown_by_paper_id_or_hash_for_view",
    "expand_markdown_placeholders",
    "ArxivAgentExecutor",
    "get_knowledge_cutoff_date",
]
