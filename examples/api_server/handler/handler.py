import aiohttp
import asyncio
import functools
import io
import json
from google.genai import types
import nltk
import os
import tarfile
import time

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.utils import new_agent_text_message, new_agent_parts_message
from datetime import date
from dateutil.relativedelta import relativedelta
from fastapi import UploadFile
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel
from typing import Literal
from .agent import generate, generate_stream, register_tool
from . import db_helper

TABLE_NAME = "ts_wikipedia_en_embed"
IMAGE_TABLE_NAME = "is_pd12m"

ARXIV_TABLE_NAME = "ts_arxiv"
ARXIV_ABSTRACT_EMBED_TABLE_NAME = "ts_arxiv_embed_abstract_srv"
ARXIV_SECTION_TABLE_NAME = "ts_arxiv_sections"
ARXIV_SECTION_EMBED_TABLE_NAME = "ts_arxiv_embed_section_text_srv"
ARXIV_QUERY_DIMENSION = 256

pool = None
nltk_initialized = False
MAX_DISTANCE = 2
MAX_SCORE = 50
MAX_CITATION_COUNT = 50
SCORING_YEAR_RANGE = 5
SELF_HOST_MODEL_SERVER_URL_BASE = os.getenv("MODEL_SERVER_URL_BASE", "http://localhost:8001")
TEI_API = os.getenv("TEI_API", None)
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

    class Config:
        json_schema_extra = {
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

async def init_db():
    global pool
    if pool is not None:
        return
    POSTGRES_HOST = os.getenv('POSTGRES_HOST')
    POSTGRES_PORT = os.getenv('POSTGRES_PORT')
    POSTGRES_USER = os.getenv('POSTGRES_USER')
    POSTGRES_PASSWORD = os.getenv('POSTGRES_PASSWORD')
    POSTGRES_DB = os.getenv('POSTGRES_DB')
    if not all([POSTGRES_HOST, POSTGRES_PORT, POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB]):
        raise EnvironmentError("One or more required environment variables are missing.")

    print(f"> Connecting to PostgreSQL at {POSTGRES_HOST}:{POSTGRES_PORT}...")
    print(f"> Using database: {POSTGRES_DB}")
    print(f"> Using table: {TABLE_NAME}")
    print(f"> Using max distance: {MAX_DISTANCE}")
    print(f"> Using max score: {MAX_SCORE}")
    pool = AsyncConnectionPool(
        conninfo=f'postgresql://{POSTGRES_USER}:{POSTGRES_PASSWORD}@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}',
        open=False, min_size=3, max_size=1000
    )
    await pool.open()

async def clean_db():
    global pool
    if pool:
        await pool.close()
        pool = None

async def init():
    await init_db()
    global nltk_initialized
    if not nltk_initialized:
        if os.environ.get('NLTK_PROXY'):
            nltk.set_proxy(os.environ['NLTK_PROXY'])
        nltk.download('punkt_tab')
        nltk_initialized = True

async def clean():
    await clean_db()

def get_pub_date_score(pub_date_year_month):
    pub_date_year_month = pub_date_year_month or 0
    today = date.today()
    start_date = today - relativedelta(years=SCORING_YEAR_RANGE)
    min_pub_date = start_date.year * 100 + start_date.month
    max_pub_date = today.year * 100 + today.month
    return max(0, min(1,
        (pub_date_year_month - min_pub_date) / (max_pub_date - min_pub_date)
    ))

def fusion_sort_key(result, vector_weight=0.9, bm25_weight=0.1):
    distance = result['distance'] if result['distance'] is not None else MAX_DISTANCE
    score = result['score'] if result['score'] is not None else 0
    normalized_score = score / MAX_SCORE
    normalized_distance = 1 - (distance / MAX_DISTANCE)
    fusion_score = vector_weight * normalized_distance + bm25_weight * normalized_score
    return fusion_score

def fusion_sort_key_arxiv(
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

def timeit(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        start_time = time.perf_counter()
        if asyncio.iscoroutinefunction(func):
            async def async_wrapper():
                result = await func(*args, **kwargs)
                end_time = time.perf_counter()
                print(f"Function {func.__name__!r} executed in {end_time - start_time:.4f}s")
                return result
            return async_wrapper()
        else:
            result = func(*args, **kwargs)
            end_time = time.perf_counter()
            print(f"Function {func.__name__!r} executed in {end_time - start_time:.4f}s")
            return result
    return wrapper

async def get_arxiv_paper_info_by_ids(ids: list, id_type: Literal["paper_id", "id", "hash"] = "id"):
    sql, values = db_helper.fetch_arxiv_paper_info(ids, id_type)
    res = await execute_query(sql, values)
    for r in res:
        r['categories'] = [r['categories']] if isinstance(
            r['categories'], str
        ) else r['categories']
        r['categories'] = [item for s in r['categories'] for item in s.split(' ')]
    return res

async def get_arxiv_paper_info_by_id(id: str, id_type: Literal["paper_id", "id", "hash"] = "id"):
    res = await get_arxiv_paper_info_by_ids([id], id_type)
    return res[0] if res else None

@timeit
async def refine_query(query: str) -> dict:
    headers = {"Content-Type": "application/json"}
    data = {
        "query": query
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(f"{SELF_HOST_MODEL_SERVER_URL_BASE}/refine_query", json=data, headers=headers) as response:
            if response.status == 200:
                return await response.json()
            else:
                print("Error:", response.status, await response.text())
                return {} # Return empty dict on error

async def text_encode(input: list, is_arxiv=False) -> list:
    headers = {"Content-Type": "application/json"}
    if TEI_API:
        print("> Using TEI API for text encoding...")
        data = {"inputs": input}
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{TEI_API}/embed", json=data, headers=headers) as response:
                if response.status == 200:
                    result = await response.json()
                    if is_arxiv:
                        for i in range(len(result)):
                            result[i] = result[i][:ARXIV_QUERY_DIMENSION]
                    return result
                else:
                    print("Error:", response.status, await response.text())
                    return []
    else:
        print("> Using self-hosted model server for text encoding...")
        data = {
            "queries": input,
            "prompt_name": "query"
        }
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{SELF_HOST_MODEL_SERVER_URL_BASE}/embedding", json=data, headers=headers) as response:
                if response.status == 200:
                    result = await response.json()
                    if is_arxiv:
                        for i in range(len(result)):
                            result[i] = result[i][:ARXIV_QUERY_DIMENSION]
                    return result
                else:
                    print("Error:", response.status, await response.text())
                    return []

async def text_encode_sig(input: list) -> list:
    headers = {"Content-Type": "application/json"}
    data = {
        "queries": input,
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(f"{SELF_HOST_MODEL_SERVER_URL_BASE}/siglip2/encode_text", json=data, headers=headers) as response:
            if response.status == 200:
                return await response.json()
            else:
                print("Error:", response.status, await response.text())
                return []

async def query_db(cur, sql=None, values=None, **kwargs):
    try:
        cursor = await cur.execute(sql, values, **kwargs)

        # Check if this is a SELECT query (has results)
        if cursor.description:
            columns = [desc[0] for desc in cursor.description]
            results = await cursor.fetchall()
            return [dict(zip(columns, row)) for row in results]
        else:
            # This is an INSERT/UPDATE/DELETE query, no results to return
            return []

    except Exception as e:
        print(f"Error executing or fetching from query: {e}")
        print(f"SQL: {sql}")
        print(f"Values: {values}")
        raise e

@timeit
async def _perform_embedding_search(
    tp_resp, v_search_tmpl_builder, table_name, ext_args={}, is_arxiv=False
):
    """Performs embedding search asynchronously."""
    print("> Embedding vector search...")
    eb_resp = await text_encode(tp_resp["sentences"], is_arxiv)
    tasks = []
    if not eb_resp: # Handle empty response from text_encode
        print("Warning: Embedding response was empty.")
        return []
    for e in eb_resp:
        sql, values = v_search_tmpl_builder(table_name, e, **ext_args)
        tasks.append(
            asyncio.create_task(
                execute_query(
                    sql,
                    values
                )
            )
        )
    e_res = await asyncio.gather(*tasks)

    # Unique embedding phrases search results
    distance_key = 'distance' if not is_arxiv else 'vector_distance'
    unique_e_res = {}
    for result_set in e_res:
        for row in result_set:
            result_id = row['id']
            result_distance = row[distance_key]
            if result_id not in unique_e_res or result_distance < unique_e_res[result_id][distance_key]:
                unique_e_res[result_id] = row
    return sorted(list(unique_e_res.values()), key=lambda x: x[distance_key])

@timeit
async def _perform_bm25_search(
    tp_resp, bm25_search_tmpl_builder, table_name, ext_args={}, is_arxiv=False
):
    """Performs BM25 search asynchronously."""
    print("> BM25 search...")
    bm25_tasks = []
    for b in tp_resp['keywords']:
        sql, values = bm25_search_tmpl_builder(table_name, b, **ext_args)
        bm25_tasks.append(
            asyncio.create_task(
                execute_query(
                    sql,
                    values
                )
            )
        )
    b_res = await asyncio.gather(*bm25_tasks)

    # Unique BM25 search results
    key = 'bm25_score' if is_arxiv else 'score'
    unique_b_res = {}
    for result_set in b_res:
        for row in result_set:
            result_id = row['id']
            result_score = row[key]
            if result_id not in unique_b_res or result_score > unique_b_res[result_id][key]:
                unique_b_res[result_id] = row
    return sorted(
        list(unique_b_res.values()),
        key=lambda x: x[key],
        reverse=True
    )

@timeit
async def _perform_img_search(tp_resp, img_search_tmpl_builder, ext_args={}):
    """Performs image search asynchronously."""
    print("> Image search...")
    ie_resp = await text_encode_sig(tp_resp['keywords'] + tp_resp['sentences']) # Use await
    tasks = []
    if not ie_resp: # Handle empty response
        print("Warning: Image embedding response was empty.")
    else:
        for ir in ie_resp:
            sql, values = img_search_tmpl_builder(
                IMAGE_TABLE_NAME, ir, **ext_args
            )
        tasks.append(
            asyncio.create_task(
                execute_query(
                    sql,
                    values
                )
            )
        )
    is_res = await asyncio.gather(*tasks)
    return is_res

async def execute_query(sql, values=None):
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            return await query_db(cur, sql, values)

@timeit
async def rerank(query, documents, max_results):
    headers = {"Content-Type": "application/json"}
    data = {
        "query": query,
        "documents": documents
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(f"{SELF_HOST_MODEL_SERVER_URL_BASE}/rerank", json=data, headers=headers) as response:
            if response.status == 200:
                return await response.json()
            else:
                print("Error:", response.status, await response.text())
                # Return a list of zeros with the same length as documents on error
                return [0] * len(documents)

def chunk_by_sentence(document):
    return nltk.sent_tokenize(document)

async def query_wikipedia(topic, max_results=100, config=QueryConfiguration()):
    # Dynamically construct the function name based on TABLE_NAME
    v_search_fn_name = f"tempalte_vector_search_{TABLE_NAME}"
    bm25_search_fn_name = f"tempalte_bm25_search_{TABLE_NAME}"
    img_search_fn_name = f""f"tempalte_vector_search_{IMAGE_TABLE_NAME}"

    if not hasattr(db_helper, v_search_fn_name):
        raise AttributeError(f"Function '{v_search_fn_name}' not found in db_helper.")
    if not hasattr(db_helper, bm25_search_fn_name):
        raise AttributeError(f"Function '{bm25_search_fn_name}' not found in db_helper.")
    if not hasattr(db_helper, img_search_fn_name):
        raise AttributeError(f"Function '{img_search_fn_name}' not found in db_helper.")
    v_search_tmpl_builder = getattr(db_helper, v_search_fn_name)
    bm25_search_tmpl_builder = getattr(db_helper, bm25_search_fn_name)
    img_search_tmpl_builder = getattr(db_helper, img_search_fn_name)
    await init()

    # Initialize final results lists
    m_res_final = []
    is_res_final = []
    # Intermediate data storage for search results
    e_res_data, b_res_data, is_res_data = [], [], []

    tp_resp = {"sentences": [topic], "keywords": [topic]}

    if config.refine_query:
        print("> Refining query...")
        tp_resp = await refine_query(topic)
        if not tp_resp:
            print("Refined query is empty, using original topic.")
            tp_resp = {"sentences": [topic], "keywords": [topic]}
        tp_resp["sentences"] = tp_resp["sentences"][:MAX_SUBQUERY_COUNT]
        tp_resp["keywords"] = tp_resp["keywords"][:MAX_SUBQUERY_COUNT]

    # Conditionally perform searches based on search_type
    tasks_to_run = []
    embedding_search_task_idx, bm25_search_task_idx, img_search_task_idx = -1, -1, -1
    current_task_idx = 0

    if config.search_type in ["text", "all"]:
        tasks_to_run.append(asyncio.create_task(
            _perform_embedding_search(tp_resp, v_search_tmpl_builder, TABLE_NAME)
        ))
        embedding_search_task_idx = current_task_idx
        current_task_idx += 1

        tasks_to_run.append(asyncio.create_task(
            _perform_bm25_search(tp_resp, bm25_search_tmpl_builder, TABLE_NAME)
        ))
        bm25_search_task_idx = current_task_idx
        current_task_idx += 1

    if config.search_type in ["image", "all"]:
        tasks_to_run.append(asyncio.create_task(
            _perform_img_search(tp_resp, img_search_tmpl_builder)
        ))
        img_search_task_idx = current_task_idx

    if tasks_to_run:
        all_task_results = await asyncio.gather(*tasks_to_run)

        if embedding_search_task_idx != -1:
            e_res_data = all_task_results[embedding_search_task_idx]
        if bm25_search_task_idx != -1:
            b_res_data = all_task_results[bm25_search_task_idx]
        if img_search_task_idx != -1:
            is_res_data = all_task_results[img_search_task_idx]

    # Process text results if requested
    if config.search_type in ["text", "all"]:
        print("> Fuse Score (Text)...")
        merged_text_results = {}
        for row in e_res_data:
            result_id = row['id']
            merged_text_results[result_id] = {**row, 'score': None}
        for row in b_res_data:
            result_id = row['id']
            if result_id in merged_text_results:
                merged_text_results[result_id].update(row)
            else:
                merged_text_results[result_id] = {**row, 'distance': None, 'similarity': None}

        if merged_text_results:
            m_res_intermediate = sorted(merged_text_results.values(),
                                     key=lambda x: x['distance'] if x['distance'] is not None else MAX_DISTANCE)
            def sort_key_fn(result):
                return fusion_sort_key(result, config.vector_weight, config.bm25_weight)
            m_res_intermediate = sorted(m_res_intermediate, key=sort_key_fn, reverse=True)
            m_res_intermediate = m_res_intermediate[:max(MAX_RERANK_INPUT_LEN, max_results*10)]

            print("> Merge chunks (Text)...")
            merged_chunks_results = {}
            for row in m_res_intermediate:
                group_key = row['source_id']
                if group_key not in merged_chunks_results:
                    merged_chunks_results[group_key] = {**row, 'chunks': []}
                # Update aggregated scores/distances for the group
                merged_chunks_results[group_key]['distance'] = min(
                    merged_chunks_results[group_key]['distance'] if merged_chunks_results[group_key]['distance'] is not None else MAX_DISTANCE,
                    row['distance'] if row['distance'] is not None else MAX_DISTANCE)
                merged_chunks_results[group_key]['similarity'] = max(
                    merged_chunks_results[group_key]['similarity'] if merged_chunks_results[group_key]['similarity'] is not None else 0,
                    row['similarity'] if row['similarity'] is not None else 0)
                merged_chunks_results[group_key]['score'] = max(
                    merged_chunks_results[group_key]['score'] if merged_chunks_results[group_key]['score'] is not None else 0,
                    row['score'] if row['score'] is not None else 0)
                merged_chunks_results[group_key]['chunks'].append({'chunk_index': row['chunk_index'], 'chunk_text': row['chunk_text']})
                merged_chunks_results[group_key]['chunks'].sort(key=lambda x: x['chunk_index'])
                # Pop individual chunk data after aggregation if it's part of the row dict itself
                merged_chunks_results[group_key].pop('chunk_index', None)
                merged_chunks_results[group_key].pop('chunk_text', None)

            m_res_intermediate = sorted(merged_chunks_results.values(),
                                     key=lambda x: x['distance'] if x['distance'] is not None else MAX_DISTANCE)
            for row in m_res_intermediate:
                for i, chunk in enumerate(row['chunks']):
                    if i > 0 and len(row['chunks']) > 1 and row['chunks'][i-1]['chunk_index'] == row['chunks'][i]['chunk_index'] - 1:
                        chunk_sentences = chunk_by_sentence(chunk['chunk_text'])
                        if len(chunk_sentences) >= 3:
                            chunk_sentences = chunk_sentences[1:]
                        row['chunks'][i]['chunk_text'] = '...'.join(chunk_sentences)
                row['text'] = '...'.join([c['chunk_text'] for c in row['chunks']])
                del row['chunks']

            if config.rerank and m_res_intermediate:
                print("> Reranking (Text)...")
                print("> Input size: ", len(m_res_intermediate))
                scores = await rerank(topic, [row['text'][:4096] for row in m_res_intermediate], max_results)
                for i in range(len(m_res_intermediate)):
                    m_res_intermediate[i]['rank_score'] = scores[i]
            else:
                for i in range(len(m_res_intermediate)):
                    m_res_intermediate[i]['rank_score'] = m_res_intermediate[i].get('score', 0)

            m_res_final = sorted(m_res_intermediate, key=lambda x: x['rank_score'], reverse=True)
            m_res_final = m_res_final[:max_results]

            print("Fusion Results (Text):")
            print(f"{'ID':<10}    {'Distance':<15}    {'Score':<15}    {'Rank Score':<15}    {'Title':<50}    {'URL':<50}    {'Text':<90}")
            print("-" * 200)
            for row in m_res_final:
                distance = f"{row['distance']:.4f}" if isinstance(row['distance'], (int, float)) else "N/A"
                score_val = f"{row['score']:.4f}" if isinstance(row['score'], (int, float)) else "N/A"
                url = row.get('url', 'N/A')
                title = f"{row['title'][:47]}..." if len(row['title']) >= 50 else row['title']
                url_display = f"{url[:47]}..." if len(url) >= 50 else url # Renamed to avoid conflict
                text_content = row['text'].replace('\n', ' ') # Renamed to avoid conflict
                start = max(0, (len(text_content) - 80) // 2)
                text_display = f"...{text_content[start:start + 80 - 6]}..." if len(text_content) > 80 else text_content
                print(
                    f"{row['id']:<10}    {distance:<15}    {score_val:<15}    {row['rank_score']:<15}    {title:<50}    {url_display:<50}    {text_display:<80}")
            for row in m_res_final: # Ensure final score is set
                row["score"] = row.get("rank_score", 0)
        else: # No text results from fusion
            m_res_final = []

    # Process image results if requested
    if config.search_type in ["image", "all"]:
        print("> Processing Image Results...")
        unique_img_results = {}
        # is_res_data is a list of lists of dicts from _perform_img_search
        for result_set in is_res_data:
            for row in result_set:
                result_id = row['id']
                result_distance = row['distance']
                if result_id not in unique_img_results or result_distance < unique_img_results[result_id]['distance']:
                    unique_img_results[result_id] = row

        is_res_final = sorted(list(unique_img_results.values()), key=lambda x: x['distance'])
        is_res_final = is_res_final[:max_results]
        for row in is_res_final:
            row["score"] = row.get("similarity", 0) # Or calculate from distance if needed

    return m_res_final, is_res_final

async def query_arxiv(topic, max_results=100, config=QueryConfiguration()):
    # Dynamically construct the function name based on TABLE_NAME
    abstract_v_search_fn_name = f"tempalte_vector_search_{ARXIV_ABSTRACT_EMBED_TABLE_NAME}"
    abstract_bm25_search_fn_name = f"tempalte_bm25_search_{ARXIV_TABLE_NAME}"
    section_v_search_fn_name = f"tempalte_vector_search_{ARXIV_SECTION_EMBED_TABLE_NAME}"
    section_bm25_search_fn_name = f"tempalte_bm25_search_{ARXIV_SECTION_TABLE_NAME}"

    if not hasattr(db_helper, abstract_v_search_fn_name):
        raise AttributeError(f"Function '{abstract_v_search_fn_name}' not found in db_helper.")
    if not hasattr(db_helper, abstract_bm25_search_fn_name):
        raise AttributeError(f"Function '{abstract_bm25_search_fn_name}' not found in db_helper.")
    if not hasattr(db_helper, section_v_search_fn_name):
        raise AttributeError(f"Function '{section_v_search_fn_name}' not found in db_helper.")
    if not hasattr(db_helper, section_bm25_search_fn_name):
        raise AttributeError(f"Function '{section_bm25_search_fn_name}' not found in db_helper.")
    abstract_v_search_tmpl_builder = getattr(db_helper, abstract_v_search_fn_name)
    abstract_bm25_search_tmpl_builder = getattr(db_helper, abstract_bm25_search_fn_name)
    section_v_search_tmpl_builder = getattr(db_helper, section_v_search_fn_name)
    section_bm25_search_tmpl_builder = getattr(db_helper, section_bm25_search_fn_name)
    await init()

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
        cache_sql, cache_values = db_helper.get_query_cache(query_cache_key)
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
        tp_resp, abstract_v_search_tmpl_builder,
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
            tp_resp, abstract_bm25_search_tmpl_builder,
            ARXIV_TABLE_NAME, ext_args=ext_args, is_arxiv=True
        )))
        abstract_bm25_search_task_idx = current_task_idx
        current_task_idx += 1

    tasks_to_run.append(asyncio.create_task(_perform_embedding_search(
        tp_resp, section_v_search_tmpl_builder,
        ARXIV_SECTION_EMBED_TABLE_NAME, ext_args=ext_args, is_arxiv=True
    )))
    section_embedding_search_task_idx = current_task_idx
    current_task_idx += 1

    if bm25_search_compatible:
        # not compatible with bm25 search
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp, section_bm25_search_tmpl_builder,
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
            merged_text_results[id]['fusion_score'] = fusion_sort_key_arxiv(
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
        paper_info_res = await get_arxiv_paper_info_by_ids(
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
        cache_sql, cache_values = db_helper.upsert_query_cache(query_cache_key, m_res_final)
        await execute_query(cache_sql, cache_values)
    else: # No text results from fusion
        m_res_final = []

    return m_res_final

async def image_encode_sig_from_file(uploaded_file: UploadFile) -> list:
    """
    Encodes an uploaded image file using the siglip2/encode_image endpoint.
    """
    form_data = aiohttp.FormData()
    form_data.add_field('files',
                       await uploaded_file.read(),
                       filename=uploaded_file.filename,
                       content_type=uploaded_file.content_type)

    # Ensure the file pointer is reset if read multiple times or passed around
    await uploaded_file.seek(0)

    async with aiohttp.ClientSession() as session:
        async with session.post(f"{SELF_HOST_MODEL_SERVER_URL_BASE}/siglip2/encode_image", data=form_data) as response:
            if response.status == 200:
                # Assuming model server returns List[List[float]] (list of embeddings)
                raw_embeddings = await response.json()
                return raw_embeddings
            else:
                print(f"Error encoding image {uploaded_file.filename}: {response.status} {await response.text()}")
                return []

async def query_image(image_file: UploadFile, max_results: int):
    """
    Performs an image-based query using an uploaded image file.
    Finds similar images from the IMAGE_TABLE_NAME.
    """

    # Dynamically construct the function name based on TABLE_NAME
    img_search_fn_name = f""f"tempalte_vector_search_{IMAGE_TABLE_NAME}"
    if not hasattr(db_helper, img_search_fn_name):
        raise AttributeError(f"Function '{img_search_fn_name}' not found in db_helper.")
    img_search_tmpl_builder = getattr(db_helper, img_search_fn_name)

    await init() # Ensure DB pool and other initializations are done

    print(f"Image query received for file: {image_file.filename}, max_results: {max_results}")

    img_embeddings = await image_encode_sig_from_file(image_file)

    if not img_embeddings:
        print("No embeddings generated for the image.")
        return [], []

    # Dynamically get the image search template builder
    img_search_fn_name = f"tempalte_vector_search_{IMAGE_TABLE_NAME}"
    if not hasattr(db_helper, img_search_fn_name):
        raise AttributeError(f"Function '{img_search_fn_name}' not found in db_helper for table {IMAGE_TABLE_NAME}.")
    img_search_tmpl_builder = getattr(db_helper, img_search_fn_name)

    tasks = []
    for emb_data in img_embeddings:
        sql, values = img_search_tmpl_builder(IMAGE_TABLE_NAME, emb_data)
        tasks.append(
            asyncio.create_task(
                execute_query(
                    sql,
                    values
                )
            )
        )

    query_results_list = await asyncio.gather(*tasks)

    # Process and merge results from potentially multiple embedding vectors (though usually one for a single image)
    unique_img_results = {}
    for result_set in query_results_list:
        for row in result_set:
            result_id = row['id'] # Assuming 'id' is the unique identifier for images
            result_distance = row.get('distance') # Assuming distance is returned

            if result_distance is None: # Skip if no distance
                continue

            if result_id not in unique_img_results or result_distance < unique_img_results[result_id]['distance']:
                unique_img_results[result_id] = row
    # Sort by distance and take top N
    sorted_images = sorted(list(unique_img_results.values()), key=lambda x: x['distance'])
    final_image_results = sorted_images[:max_results]

    # Add 'score' field, e.g., based on similarity (1 - normalized_distance) or directly from model if available
    for row in final_image_results:
        row["score"] = row.get("similarity", 1.0 - (row['distance'] if row['distance'] is not None else MAX_DISTANCE) / MAX_DISTANCE)
        # Ensure all required fields for SearchResultImageItem are present or have defaults
        row.setdefault('caption', row.get('title', 'N/A')) # Example: use title if caption missing
        row.setdefault('processed_storage_id', 'N/A')
        row.setdefault('aspect_ratio', 1.0)
        row.setdefault('exif', {})
        row.setdefault('source', [])
    # For query_image, text results are typically empty.
    return [], final_image_results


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
    res = await get_arxiv_paper_info_by_id(paper_id, id_type="paper_id")
    return res


async def get_arxiv_meta_by_hash(hash: str):
    """
    Get an arxiv paper metadata by its hash.
    """
    res = await get_arxiv_paper_info_by_id(hash, id_type="hash")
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

        elif chunk_type == "tool_calls_start":
            tool_calls_info = [{"name": tc["name"], "args": tc["args"]} for tc in chunk["tool_calls"]]
            yield [{"text": f"🔧 Calling tools: {', '.join([tc['name'] for tc in tool_calls_info])}", "kind": "text", "tool_calls": tool_calls_info}]

        elif chunk_type == "tool_result":
            tool_name = chunk["tool_name"]
            result = chunk["result"]
            if "error" in result:
                yield [{"text": f"❌ Tool {tool_name} failed: {result['error']}", "kind": "text"}]
            else:
                yield [{"text": f"✅ Tool {tool_name} completed", "kind": "text", "tool_result": result}]

        elif chunk_type == "final":
            final_content = chunk.get("content", "")
            thinking = chunk.get("thinking", "")
            tool_calls = chunk.get("tool_calls", [])
            tool_results = chunk.get("tool_results", [])

            # Return final response
            response = [{"text": final_content, "kind": "text", "streaming": False}]

            if thinking:
                response.append({"text": f"<think>{thinking}</think>", "kind": "text", "streaming": False})

            if tool_calls and tool_results:
                response.append({"text": "🔧 Tool execution completed", "kind": "text", "tool_results": tool_results, "streaming": False})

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
    asyncio.run(query_wikipedia("what is an ai model"))
