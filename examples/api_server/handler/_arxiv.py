import aiohttp
import asyncio
import io
import json
import os
import re
import tarfile

from .agent import generate, generate_stream
from .agent import register_tool
from ._shared import MAX_DISTANCE, MAX_SCORE
from .db import SUB_QUERY_COUNT, escape_bm25_query_simple, execute_query
from .handler import (
    refine_query,
    perform_embedding_search as _perform_embedding_search,
    perform_bm25_search as _perform_bm25_search,
    rerank,
)
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.utils import new_agent_parts_message
from datetime import date
from dateutil.relativedelta import relativedelta
from google.genai import types
from pydantic import BaseModel
from pydantic import ConfigDict
from typing import Literal

ARXIV_TABLE_NAME = "ts_arxiv"
ARXIV_ABSTRACT_EMBED_TABLE_NAME = "ts_arxiv_embed_abstract_srv"
ARXIV_SECTION_TABLE_NAME = "ts_arxiv_sections"
ARXIV_SECTION_EMBED_TABLE_NAME = "ts_arxiv_embed_section_text_srv"

DEFAULT_DATE_RANGE_START = 0
DEFAULT_DATE_RANGE_END = 999999

MAX_CITATION_COUNT = 50
SCORING_YEAR_RANGE = 5
MAX_RERANK_INPUT_LEN = 70
MAX_SUBQUERY_COUNT = 3
MIN_DATE_RANGE = 0
MAX_DATE_RANGE = 999999
VECTOR_SOURCE = 0.9
BM25_SOURCE = 0.1
VECTOR_WEIGHT = 0.75
BM25_WEIGHT = 0.05
REFERENCE_WEIGHT = 0.15
DATE_WEIGHT = 0.05


def assert_categories(categories: list[str]) -> str:
    for c in categories:
        if not isinstance(c, str):
            raise ValueError(f"Category must be a list[str] (https://arxiv.org/category_taxonomy): {c}")
        if re.match(r'^[a-zA-Z0-9]+\.[a-zA-Z0-9]+$', c) is None:
            raise ValueError(f"Category must be a valid category (https://arxiv.org/category_taxonomy): {c}")
    return categories


def assert_id(id: str) -> str:
    id = str(id)
    if re.match(r'^[a-zA-Z0-9]+\.?[a-zA-Z0-9]+$', id) is None:
        raise ValueError(f"ID must be a valid ID (https://info.arxiv.org/help/arxiv_identifier.html): {id}")
    return id


def tempalte_vector_search_ts_arxiv_embed_abstract_srv(
    table_name: str, e: any,
    categories: list[str] = None,
    date_range_start: int = None,
    date_range_end: int = None
) -> tuple:
    if categories:
        assert_categories(categories)
        categories_str = f"""AND ts_arxiv.categories_flat && ARRAY['{"','".join(categories)}']"""
    else:
        categories_str = ""
    sql = f"""SELECT {table_name}.id, citation_count, pub_date_year_month,
        ({table_name}.vector <-> %s::vector) as vector_distance,
        (1 / (1 + ({table_name}.vector <-> %s::vector))) as vector_similarity
        FROM {table_name}, ts_arxiv
        WHERE ts_arxiv.id = {table_name}.id {categories_str}
        AND ts_arxiv.pub_date_year_month >= %s
        AND ts_arxiv.pub_date_year_month <= %s
        ORDER BY ({table_name}.vector <-> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = (
        e, e,
        date_range_start or DEFAULT_DATE_RANGE_START,
        date_range_end or DEFAULT_DATE_RANGE_END,
        e, 0, SUB_QUERY_COUNT
    )
    return sql, values


def tempalte_vector_search_ts_arxiv_embed_section_text_srv(
    table_name: str, e: any,
    categories: list[str] = None,
    date_range_start: int = None,
    date_range_end: int = None
) -> tuple:
    ref_table = "ts_arxiv"
    if categories:
        assert_categories(categories)
        categories_str = f"""AND ts_arxiv.categories_flat && ARRAY['{"','".join(categories)}']"""
    else:
        categories_str = ""
    sql = f"""SELECT {table_name}.id, {ref_table}.citation_count,
        {ref_table}.pub_date_year_month,
        ({table_name}.introduction_vector <-> %s::vector) as vector_distance,
        (1 / (1 + ({table_name}.introduction_vector <-> %s::vector))) as vector_similarity
        FROM {table_name}, {ref_table}
        WHERE {ref_table}.id = {table_name}.id {categories_str}
        AND {ref_table}.pub_date_year_month >= %s
        AND {ref_table}.pub_date_year_month <= %s
        ORDER BY ({table_name}.introduction_vector <-> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = (
        e, e,
        date_range_start or DEFAULT_DATE_RANGE_START,
        date_range_end or DEFAULT_DATE_RANGE_END,
        e, 0, SUB_QUERY_COUNT
    )
    return sql, values


def tempalte_bm25_search_ts_arxiv(
    table_name: str, b: any,
    categories: list[str] = None,
    date_range_start: int = None,
    date_range_end: int = None
) -> tuple:
    b = escape_bm25_query_simple(b)
    sql = f"""SELECT id, citation_count, pub_date_year_month,
        paradedb.score(id) as bm25_score
        FROM {table_name} WHERE title @@@ %s OR abstract @@@ %s
        ORDER BY bm25_score DESC OFFSET %s LIMIT %s"""
    values = (b, b, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_bm25_search_ts_arxiv_sections(
    table_name: str, b: any,
    categories: list[str] = None,
    date_range_start: int = DEFAULT_DATE_RANGE_START,
    date_range_end: int = DEFAULT_DATE_RANGE_END
) -> tuple:
    b = escape_bm25_query_simple(b)
    # TODO:
    # should fetch citation_count, pub_date_year_month from ts_arxiv
    # but bm25 search is not compatible for join
    sql = f"""SELECT id, paradedb.score(id) as bm25_score
        FROM {table_name} WHERE introduction_text @@@ %s
        ORDER BY bm25_score DESC OFFSET %s LIMIT %s"""
    values = (b, 0, SUB_QUERY_COUNT)
    return sql, values


def fetch_arxiv_paper_info(
    ids: list, id_type: Literal["paper_id", "id", "hash"] = "id"
) -> tuple:
    sql = f"""SELECT ts_arxiv.id, ts_arxiv.paper_id, ts_arxiv.submitter,
        ts_arxiv.authors, ts_arxiv.title, ts_arxiv.comments,
        ts_arxiv.journal_ref, ts_arxiv.doi, ts_arxiv.report_no,
        ts_arxiv.versions, ts_arxiv.url, ts_arxiv.license,
        ts_arxiv.abstract, ts_arxiv.categories, ts_arxiv.citation_count,
        ts_arxiv.pub_date_year_month,
        ts_arxiv_sections.introduction_text as introduction,
        ts_arxiv.hash
        FROM ts_arxiv
        LEFT JOIN ts_arxiv_sections ON ts_arxiv.id = ts_arxiv_sections.id
        WHERE ts_arxiv.{id_type}
        IN ('{"','".join([assert_id(id) for id in ids])}')"""
    return sql, ()


# CREATE TABLE IF NOT EXISTS sc_query_cache (
#     id SERIAL PRIMARY KEY,
#     query TEXT NOT NULL,
#     result JSONB NOT NULL,
#     touched_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
# );

# CREATE UNIQUE INDEX IF NOT EXISTS idx_sc_query_cache_query ON sc_query_cache (query);
# CREATE INDEX IF NOT EXISTS idx_sc_query_cache_touched_at ON sc_query_cache (touched_at);


def upsert_query_cache(query: any, result: any) -> tuple:
    sql = f"""INSERT INTO sc_query_cache (query, result, touched_at) VALUES (%s, %s::jsonb, NOW())
        ON CONFLICT (query) DO UPDATE SET result = EXCLUDED.result, touched_at = NOW()"""
    return sql, (json.dumps(query), json.dumps(result))


def get_query_cache(query: any) -> tuple:
    sql = f"""SELECT result FROM sc_query_cache WHERE query = %s AND touched_at > NOW() - INTERVAL '1 week'"""
    return sql, (json.dumps(query),)


def get_pub_date_score(pub_date_year_month):
    pub_date_year_month = pub_date_year_month or 0
    today = date.today()
    start_date = today - relativedelta(years=SCORING_YEAR_RANGE)
    min_pub_date = start_date.year * 100 + start_date.month
    max_pub_date = today.year * 100 + today.month
    return max(0, min(1,
        (pub_date_year_month - min_pub_date) / (max_pub_date - min_pub_date)
    ))


def fusion_sort_key(
    result, vector_weight=VECTOR_WEIGHT, bm25_weight=BM25_WEIGHT,
    reference_weight=REFERENCE_WEIGHT, date_weight=DATE_WEIGHT
):
    vector_distance = result['vector_distance'] if result.get('vector_distance') is not None else MAX_DISTANCE
    bm25_score = result['bm25_score'] if result.get('bm25_score') is not None else 0
    normalized_bm25_score = bm25_score / MAX_SCORE
    normalized_vector_distance = 1 - (vector_distance / MAX_DISTANCE)
    fusion_score = vector_weight * normalized_vector_distance \
        + bm25_weight * normalized_bm25_score \
        + reference_weight * result['citation_score'] \
        + date_weight * result['date_score']
    return fusion_score


async def get_paper_info_by_ids(ids: list, id_type: Literal["paper_id", "id", "hash"] = "id"):
    sql, values = fetch_arxiv_paper_info(ids, id_type)
    res = await execute_query(sql, values)
    for r in res:
        r['categories'] = [r['categories']] if isinstance(
            r['categories'], str
        ) else r['categories']
        r['categories'] = [item for s in r['categories'] for item in s.split(' ')]
        r['introduction'] = r['introduction'] or ''
    return res


async def get_paper_info_by_id(id: str, id_type: Literal["paper_id", "id", "hash"] = "id"):
    res = await get_paper_info_by_ids([id], id_type)
    return res[0] if res else None


class QueryConfiguration(BaseModel):
    refine_query: bool = True
    rerank: bool = True
    vector_source: float = VECTOR_SOURCE
    bm25_source: float = BM25_SOURCE
    vector_weight: float = VECTOR_WEIGHT
    bm25_weight: float = BM25_WEIGHT
    reference_weight: float = REFERENCE_WEIGHT
    date_weight: float = DATE_WEIGHT
    search_type: Literal["text", "image", "all"] = "text"
    categories: list[str] = None
    date_range_start: int = MIN_DATE_RANGE
    date_range_end: int = MAX_DATE_RANGE
    refresh: bool = False
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "refine_query": True,
                "rerank": True,
                "vector_source": VECTOR_SOURCE,
                "bm25_source": BM25_SOURCE,
                "vector_weight": VECTOR_WEIGHT,
                "bm25_weight": BM25_WEIGHT,
                "reference_weight": REFERENCE_WEIGHT,
                "date_weight": DATE_WEIGHT,
                "search_type": "text",
                "categories": ["cs.AI", "cs.LG"],
                "date_range_start": 198905,
                "date_range_end": 198907,
                "refresh": False
            }
        }
    )


async def query_arxiv(topic, max_results=100, config=QueryConfiguration()):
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
        query_cache = await execute_query(cache_sql, cache_values)
        if query_cache:
            print(f"🔍 Query cache hit: {query_cache_key}")
            return query_cache[0]['result']
        else:
            print(f"🔍 Query cache miss: {query_cache_key}")

    # Initialize final results lists
    m_res_final = []
    # Intermediate data storage for search results
    abstract_e_res_data, abstract_b_res_data, \
        section_e_res_data, section_b_res_data \
            = [], [], [], []

    tp_resp = {"sentences": [topic], "keywords": [topic]}

    if config.refine_query:
        print("> Refining query...")
        tp_resp = await refine_query(topic)
        print(tp_resp)
        if not tp_resp:
            print("Refined query is empty, using original topic.")
            tp_resp = {"sentences": [topic], "keywords": [topic]}
        tp_resp["sentences"] = tp_resp["sentences"][:MAX_SUBQUERY_COUNT]
        tp_resp["keywords"] = tp_resp["keywords"][:MAX_SUBQUERY_COUNT]

    # Conditionally perform searches based on search_type
    tasks_to_run = []
    abstract_embedding_search_task_idx, abstract_bm25_search_task_idx, \
        section_embedding_search_task_idx, section_bm25_search_task_idx \
            = -1, -1, -1, -1
    current_task_idx = 0

    ext_args={
        "categories": config.categories,
        "date_range_start": config.date_range_start,
        "date_range_end": config.date_range_end
    }

    tasks_to_run.append(asyncio.create_task(_perform_embedding_search(
        tp_resp, tempalte_vector_search_ts_arxiv_embed_abstract_srv,
        ARXIV_ABSTRACT_EMBED_TABLE_NAME, ext_args=ext_args, is_arxiv=True
    )))
    abstract_embedding_search_task_idx = current_task_idx
    current_task_idx += 1

    bm25_search_compatible = ext_args['categories'] is None \
        and (ext_args['date_range_start'] is None or ext_args['date_range_start'] == MIN_DATE_RANGE) \
        and (ext_args['date_range_end'] is None or ext_args['date_range_end'] == MAX_DATE_RANGE)

    if bm25_search_compatible:
        # not compatible with bm25 search
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp, tempalte_bm25_search_ts_arxiv,
            ARXIV_TABLE_NAME, ext_args=ext_args, is_arxiv=True
        )))
        abstract_bm25_search_task_idx = current_task_idx
        current_task_idx += 1

    tasks_to_run.append(asyncio.create_task(_perform_embedding_search(
        tp_resp, tempalte_vector_search_ts_arxiv_embed_section_text_srv,
        ARXIV_SECTION_EMBED_TABLE_NAME, ext_args=ext_args, is_arxiv=True
    )))
    section_embedding_search_task_idx = current_task_idx
    current_task_idx += 1

    if bm25_search_compatible:
        # not compatible with bm25 search
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp, tempalte_bm25_search_ts_arxiv_sections,
            ARXIV_SECTION_TABLE_NAME, ext_args=ext_args, is_arxiv=True
        )))
        section_bm25_search_task_idx = current_task_idx
        current_task_idx += 1

    if tasks_to_run:
        all_task_results = await asyncio.gather(*tasks_to_run)

        if abstract_embedding_search_task_idx != -1:
            abstract_e_res_data = all_task_results[abstract_embedding_search_task_idx]
        if abstract_bm25_search_task_idx != -1:
            abstract_b_res_data = all_task_results[abstract_bm25_search_task_idx]
        if section_embedding_search_task_idx != -1:
            section_e_res_data = all_task_results[section_embedding_search_task_idx]
        if section_bm25_search_task_idx != -1:
            section_b_res_data = all_task_results[section_bm25_search_task_idx]

    # Process text results if requested
    print("> Fuse Score...")
    merged_text_results = {}
    for rs in [abstract_e_res_data, abstract_b_res_data, section_e_res_data, section_b_res_data]:
        for row in rs:
            id = row['id']
            row = {
                'citation_score': min(1, (row.get('citation_count') or 0) / MAX_CITATION_COUNT),
                'date_score': get_pub_date_score(row.get('pub_date_year_month')),
                'vector_distance': MAX_DISTANCE, 'vector_similarity': 0,
                'bm25_score': 0, **row,
            }
            if id not in merged_text_results:
                merged_text_results[id] = row
            else:
                merged_text_results[id] = {
                    **row, 'vector_distance': min(
                        merged_text_results[id]['vector_distance'],
                        row['vector_distance']
                    ),
                    'vector_similarity': max(
                        merged_text_results[id]['vector_similarity'],
                        row['vector_similarity']
                    ),
                    'bm25_score': max(
                        merged_text_results[id]['bm25_score'],
                        row['bm25_score']
                    ),
                }
            merged_text_results[id]['fusion_score'] = fusion_sort_key(
                merged_text_results[id], config.vector_weight, config.bm25_weight,
                config.reference_weight, config.date_weight
            )

    if merged_text_results:
        # Pre-sort by fusion score
        m_res_intermediate = sorted(
            merged_text_results.values(), key=lambda x: x['fusion_score'], reverse=True
        )
        m_res_intermediate = m_res_intermediate[:min(MAX_RERANK_INPUT_LEN, max_results * 10)]

        # fetch abstract and section text
        paper_info_res = await get_paper_info_by_ids(
            [row['id'] for row in m_res_intermediate]
        )
        paper_info_map = {}
        for row in paper_info_res:
            paper_info_map[row['id']] = row
        for row in m_res_intermediate:
            row.update({
                **paper_info_map[row['id']],
                'introduction': paper_info_map[row['id']].get('introduction') or ''
            })

        # Rerank
        if config.rerank and m_res_intermediate:
            print("> Reranking...")
            print("> Input size: ", len(m_res_intermediate))
            scores = await rerank(topic, ['\n'.join([
               f"Title: {row['title']}",
               f"Abstract: {row['abstract'][:1024]}",
               f"Introduction: {row['introduction'][:1024]}"
            ]) for row in m_res_intermediate], max_results)
            for i in range(len(m_res_intermediate)):
                m_res_intermediate[i]['rank_score'] = scores[i]
        else:
            for i in range(len(m_res_intermediate)):
                m_res_intermediate[i]['rank_score'] = m_res_intermediate[i]['fusion_score']

        m_res_final = sorted(m_res_intermediate, key=lambda x: x['rank_score'], reverse=True)
        m_res_final = m_res_final[:max_results]

        print("Final Results:")
        print(f"{'ID':<8}   {'Vector':<8}   {'BM25':<8}   {'CIT':<8}   {'Date':<8}   {'Fusion':<8}   {'Rank':<8}   {'Title':<30}   {'URL':<40}   {'Text':<47}")
        print("-" * 200)
        for row in m_res_final:
            distance = f"{row['vector_distance']:.4f}" if isinstance(row['vector_distance'], (int, float)) else "N/A"
            bm25_score = f"{row['bm25_score']:.4f}" if isinstance(row['bm25_score'], (int, float)) else "N/A"
            citation_score = f"{row['citation_score']:.4f}" if isinstance(row['citation_score'], (int, float)) else "N/A"
            date_score = f"{row['date_score']:.4f}" if isinstance(row['date_score'], (int, float)) else "N/A"
            fusion_score = f"{row['fusion_score']:.4f}" if isinstance(row['fusion_score'], (int, float)) else "N/A"
            rank_score = f"{row['rank_score']:.4f}" if isinstance(row['rank_score'], (int, float)) else "N/A"
            title = f"{row['title'][:27]}..." if len(row['title']) >= 30 else row['title']
            url = f"{row['url'][:37]}..." if len(row['url']) >= 40 else row['url']
            text = '\n'.join([row['abstract'], row['introduction']]).replace('\n', ' ')
            start = max(0, (len(text) - 47) // 2)
            text_display = f"...{text[start:start + 47 - 6]}..." if len(text) > 47 else text
            print(
                f"{row['id']:<8}   {distance:<8}   {bm25_score:<8}   {citation_score:<8}   {date_score:<8}   {fusion_score:<8}   {rank_score:<8}   {title:<30}   {url:<40}   {text_display:<50}")

        # Clean up
        for row in m_res_final:
            del row['id']

        # Update query cache
        print("🔍 Update query cache for: ", query_cache_key)
        cache_sql, cache_values = upsert_query_cache(query_cache_key, m_res_final)
        await execute_query(cache_sql, cache_values)
    else: # No text results from fusion
        m_res_final = []

    return m_res_final




async def download_paper_tar(hash: str) -> str:
    paper_tar_url = f"{os.getenv('S3_ROOT')}/artifacts_{hash}.tar"
    print(f"⏬ Downloading: {paper_tar_url}")
    async with aiohttp.ClientSession() as session:
        async with session.get(paper_tar_url) as response:
            tar_data = await response.read()
            with tarfile.open(fileobj=io.BytesIO(tar_data), mode='r:*') as tar:
                for member in tar.getmembers():
                    if member.name.endswith('.md'):
                        f = tar.extractfile(member)
                        if f:
                            content = f.read().decode('utf-8')
                            return content
    return None


async def get_arxiv_meta_by_paper_id(paper_id: str):
    """
    Get an arxiv paper metadata by its ID.
    """
    res = await get_paper_info_by_id(paper_id, id_type="paper_id")
    return res


async def get_arxiv_meta_by_hash(hash: str):
    """
    Get an arxiv paper metadata by its hash.
    """
    res = await get_paper_info_by_id(hash, id_type="hash")
    return res


async def get_arxiv_markdown_by_hash(hash: str):
    """
    Get an arxiv paper markdown by its hash.
    """
    res = await get_arxiv_meta_by_hash(hash)
    if not res:
        return None
    try:
        markdown = await download_paper_tar(res['hash'])
        if not markdown:
            return None
    except Exception as e:
        print('⚠️', e)
    return '\n\n'.join([
        f"# {res['title']}",
        f"## Abstract\n{res['abstract']}",
        f"## Introduction\n{res['introduction']}",
    ])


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
                max_results = int(params.get('max_results', 10))
            except (ValueError, TypeError):
                return [{"data": {"error": "Parameter 'max_results' must be an integer"}, "kind": "data"}]
            result = await query_arxiv(topic, max_results=max_results) # Make sure your function accepts this
            return [{"data": {"papers": result}, "kind": "data"}]
        elif method == 'get_arxiv_paper_meta':
            paper_id = params.get('paper_id', '').strip()
            if not paper_id:
                return [{"data": {"error": "Missing required field in params: paper_id"}, "kind": "data"}]
            result = await get_arxiv_meta_by_paper_id(paper_id)
            return [{
                "data": {"paper_metadata": result} if result else {"error": f"Paper not found: {paper_id}"},
                "kind": "data"
            }]
        elif method == 'get_arxiv_paper_markdown':
            paper_hash = params.get('paper_hash', '').strip()
            if not paper_hash:
                return [{"data": {"error": "Missing required field in params: paper_hash"}, "kind": "data"}]
            result = await get_arxiv_markdown_by_hash(paper_hash)
            return [{
                "data": {"paper_markdown": result} if result else {"error": f"Paper not found: {paper_hash}"},
                "kind": "data"
            }]
        else:
            return [{"data": {"error": f"Unknown method: {method}"}, "kind": "data"}]
    except Exception as e:
            return [{"data": {"error": f"Execution failed: {str(e)}"}, "kind": "data"}]

tools = [
    types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name='query_arxiv_papers',
                description='Query arxiv papers by topic',
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        'topic': {
                            'type': 'string',
                            'description': 'The search topic or keywords.',
                        },
                        'max_results': {
                            'type': 'integer',
                            'description': 'The maximum number of results to return.',
                        },
                    },
                    required=['topic']
                )
            )
        ]
    ),
    types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name='get_arxiv_paper_meta',
                description='Get arxiv paper metadata by paper ID.',
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        'paper_id': {
                            'type': 'string',
                            'description': 'The ArXiv paper ID (e.g., 2506.08330).',
                        },
                    },
                    required=['paper_id']
                )
            )
        ]
    ),
    types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name='get_arxiv_paper_markdown',
                description='Get arxiv paper markdown by paper hash.',
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        'paper_hash': {
                            'type': 'string',
                            'description': 'The hash value of the paper (32 or 64 character hex string) in paper metadata.',
                        },
                    },
                    required=['paper_hash']
                )
            )
        ]
    )
]


# Register tool functions
register_tool('query_arxiv_papers', query_arxiv)
register_tool('get_arxiv_paper_meta', get_arxiv_meta_by_paper_id)
register_tool('get_arxiv_paper_markdown', get_arxiv_markdown_by_hash)


async def handle_llm_input(input_data: str, streaming=False):
    """Handle LLM input with optional streaming support

    Args:
        input_data: Input prompt
        streaming: If True, use streaming mode. If False, use non-streaming mode.

    Returns:
        If streaming=False: List of response messages
        If streaming=True: AsyncGenerator yielding streaming chunks
    """
    if streaming:
        return handle_llm_input_stream(input_data)
    else:
        # Use the generate function for non-streaming mode
        res = await generate(input_data, tools=tools)

        # Handle the response based on its type
        if isinstance(res, dict) and res.get("type") == "final":
            content = res.get("content", "")
            thinking = res.get("thinking", "")
            tool_calls = res.get("tool_calls", [])
            tool_results = res.get("tool_results", [])

            response = [{"text": content, "kind": "text"}]

            if thinking:
                response.append({"text": f"<think>{thinking}</think>", "kind": "text"})

            if tool_calls and tool_results:
                response.append({"text": "🔧 Tool execution completed", "kind": "text", "tool_results": tool_results})

            return response
        else:
            print('⚠️', res)
            return [{"text": 'Something went wrong. Please try again.', "kind": "text"}]


async def handle_llm_input_stream(input_data: str):
    """Handle LLM input with streaming support and thinking output"""
    async for chunk in generate_stream(input_data, tools=tools):
        chunk_type = chunk.get("type")

        if chunk_type == "text":
            yield [{"text": chunk["content"], "kind": "text", "streaming": True}]

        elif chunk_type == "thinking":
            yield [{"text": f"<think>{chunk['content']}</think>", "kind": "text", "streaming": True}]

        elif chunk_type == "final":
            final_content = chunk.get("content", "")
            thinking = chunk.get("thinking", "")

            # Return final response
            response = [{"text": final_content, "kind": "text", "streaming": False}]

            if thinking:
                response.append({"text": f"<think>{thinking}</think>", "kind": "text", "streaming": False})

            yield response
            return


# --8<-- [start:ArxivAgent]
class ArxivAgent:
    """Arxiv Agent."""
    async def invoke(self, context: RequestContext) -> list:
        input_data, input_text = None, None
        print('[USER]:')
        print(context.message.parts)
        for part in context.message.parts:
            if part.root.kind == "data":
                input_data = part.root.data
                break
            elif part.root.kind == "text":
                input_text = part.root.text
                break
        if input_data:
            return await handle_data_input(input_data)
        if input_text:
            return await handle_llm_input(input_text, streaming=False)
        return [{"data": {"error": "No valid input data found"}, "kind": "data"}]
# --8<-- [end:ArxivAgent]


# --8<-- [start:ArxivAgentExecutor_init]
class ArxivAgentExecutor(AgentExecutor):
    """Arxiv AgentExecutor."""

    def __init__(self):
        self.agent = ArxivAgent()

    # --8<-- [end:ArxivAgentExecutor_init]
    # --8<-- [start:ArxivAgentExecutor_execute]
    async def execute(
        self,
        context: RequestContext,
        event_queue: EventQueue,
    ) -> None:
        # Check if this is a streaming request
        input_data, input_text = None, None
        for part in context.message.parts:
            if part.root.kind == "data":
                input_data = part.root.data
                break
            elif part.root.kind == "text":
                input_text = part.root.text
                break

        # For streaming requests, use streaming mode
        if input_text:
            async for chunk in handle_llm_input_stream(input_text):
                await event_queue.enqueue_event(new_agent_parts_message(chunk))
        elif input_data:
            result = await handle_data_input(input_data)
            await event_queue.enqueue_event(new_agent_parts_message(result))
        else:
            error_result = [{"data": {"error": "No valid input data found"}, "kind": "data"}]
            await event_queue.enqueue_event(new_agent_parts_message(error_result))
    # --8<-- [end:ArxivAgentExecutor_execute]

    # --8<-- [start:ArxivAgentExecutor_cancel]
    async def cancel(
        self, context: RequestContext, event_queue: EventQueue
    ) -> None:
        raise Exception('cancel not supported')
    # --8<-- [end:ArxivAgentExecutor_cancel]


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    asyncio.run(query_arxiv("cuda"))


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
    "VECTOR_SOURCE",
    "BM25_SOURCE",
    "VECTOR_WEIGHT",
    "BM25_WEIGHT",
    "REFERENCE_WEIGHT",
    "DATE_WEIGHT",
    "query_arxiv",
    "QueryConfiguration",
    "get_arxiv_meta_by_paper_id",
    "get_arxiv_meta_by_hash",
    "get_arxiv_markdown_by_hash",
    "ArxivAgentExecutor",
]
