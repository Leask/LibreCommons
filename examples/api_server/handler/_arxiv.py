import aiohttp
import asyncio
import io
import json
import os
import re
import tarfile

from .agent import create_chat, register_tool, get_or_create_chat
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
from typing import Literal, Optional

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
# TITLE_BM25_SHARE = 0.2
# ABSTRACT_BM25_SHARE = 0.1
# INTRODUCTION_BM25_SHARE = 0.1
# ABSTRACT_VECTOR_SHARE = 0.3
# INTRODUCTION_VECTOR_SHARE = 0.3
TITLE_BM25_WEIGHT = 0.2
ABSTRACT_BM25_WEIGHT = 0.1
INTRODUCTION_BM25_WEIGHT = 0.1
ABSTRACT_VECTOR_WEIGHT = 0.2
INTRODUCTION_VECTOR_WEIGHT = 0.2
REFERENCE_WEIGHT = 0.1
DATE_WEIGHT = 0.1
CACHE_VERSION = '3.0.4'
MAX_RESULTS = 20


def assert_categories(categories: list[str]) -> list[str]:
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


def tempalte_vector_search_ts_arxiv_abstract(table_name: str, e: any) -> tuple:
    sql = f"""SELECT id, (vector <-> %s::vector) as abstract_vector_distance,
        (1 / (1 + (vector <-> %s::vector))) as abstract_vector_similarity
        FROM {table_name}
        ORDER BY (vector <-> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = (e, e, e, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_vector_search_ts_arxiv_introduction(table_name: str, e: any) -> tuple:
    sql = f"""SELECT id,
        (introduction_vector <-> %s::vector) as introduction_vector_distance,
        (1 / (1 + (introduction_vector <-> %s::vector))) as introduction_vector_similarity
        FROM {table_name}
        ORDER BY (introduction_vector <-> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = (e, e, e, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_bm25_search_ts_arxiv_title(table_name: str, b: any) -> tuple:
    b = escape_bm25_query_simple(b)
    sql = f"""SELECT id, paradedb.score(id) as title_bm25_score
        FROM {table_name} WHERE title @@@ %s
        ORDER BY title_bm25_score DESC OFFSET %s LIMIT %s"""
    values = (b, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_bm25_search_ts_arxiv_abstract(table_name: str, b: any) -> tuple:
    b = escape_bm25_query_simple(b)
    sql = f"""SELECT id, paradedb.score(id) as abstract_bm25_score
        FROM {table_name} WHERE abstract @@@ %s
        ORDER BY abstract_bm25_score DESC OFFSET %s LIMIT %s"""
    values = (b, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_bm25_search_ts_arxiv_introduction(table_name: str, b: any) -> tuple:
    b = escape_bm25_query_simple(b)
    sql = f"""SELECT id, paradedb.score(id) as introduction_bm25_score
        FROM {table_name} WHERE introduction_text @@@ %s
        ORDER BY introduction_bm25_score DESC OFFSET %s LIMIT %s"""
    values = (b, 0, SUB_QUERY_COUNT)
    return sql, values


def fetch_arxiv_paper_info(
    ids: list, id_type: Literal["paper_id", "id", "hash"] = "id",
    categories: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE,
) -> tuple:
    if categories:
        assert_categories(categories)
        categories_str = f""" AND ts_arxiv.categories_flat && ARRAY['{"','".join(categories)}']::text[]"""
    else:
        categories_str = ""
    sql = f"""SELECT ts_arxiv.id, ts_arxiv.paper_id, ts_arxiv.submitter,
        ts_arxiv.authors, ts_arxiv.title, ts_arxiv.comments,
        ts_arxiv.journal_ref, ts_arxiv.doi, ts_arxiv.report_no,
        ts_arxiv.versions, ts_arxiv.url, ts_arxiv.license,
        ts_arxiv.abstract, ts_arxiv.categories, ts_arxiv.citation_count,
        ts_arxiv.pub_date_year_month,
        ts_arxiv_sections.introduction_text as introduction,
        ts_arxiv.hash
        FROM ts_arxiv LEFT JOIN ts_arxiv_sections
        ON ts_arxiv.id = ts_arxiv_sections.id
        WHERE ts_arxiv.{id_type} IN ('{"','".join([assert_id(id) for id in ids])}')
        AND ts_arxiv.pub_date_year_month BETWEEN %s AND %s {categories_str}"""
    return sql, (date_range_start, date_range_end)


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
        (pub_date_year_month - min_pub_date) / (max_pub_date - min_pub_date)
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
    title_bm25_score = result['title_bm25_score'] if result.get('title_bm25_score') is not None else 0
    abstract_bm25_score = result['abstract_bm25_score'] if result.get('abstract_bm25_score') is not None else 0
    introduction_bm25_score = result['introduction_bm25_score'] if result.get('introduction_bm25_score') is not None else 0
    abstract_vector_distance = result['abstract_vector_distance'] if result.get('abstract_vector_distance') is not None else MAX_DISTANCE
    introduction_vector_distance = result['introduction_vector_distance'] if result.get('introduction_vector_distance') is not None else MAX_DISTANCE
    normalized_title_bm25_score = title_bm25_score / MAX_SCORE
    normalized_abstract_bm25_score = abstract_bm25_score / MAX_SCORE
    normalized_introduction_bm25_score = introduction_bm25_score / MAX_SCORE
    normalized_abstract_vector_distance = 1 - (abstract_vector_distance / MAX_DISTANCE)
    normalized_introduction_vector_distance = 1 - (introduction_vector_distance / MAX_DISTANCE)
    fusion_score = title_bm25_weight * normalized_title_bm25_score \
        + abstract_bm25_weight * normalized_abstract_bm25_score \
        + introduction_bm25_weight * normalized_introduction_bm25_score \
        + abstract_vector_weight * normalized_abstract_vector_distance \
        + introduction_vector_weight * normalized_introduction_vector_distance \
        + reference_weight * result['citation_score'] \
        + date_weight * result['date_score']
    return fusion_score


async def get_paper_info_by_ids(
    ids: list, id_type: Literal["paper_id", "id", "hash"] = "id",
    categories: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE,
):
    sql, values = fetch_arxiv_paper_info(
        ids, id_type, categories, date_range_start, date_range_end
    )
    res = await execute_query(sql, values)
    for r in res:
        r['categories'] = [r['categories']] if isinstance(
            r['categories'], str
        ) else r['categories']
        r['categories'] = [item for s in r['categories'] for item in s.split(' ')]
        r['introduction'] = r['introduction'] or ''
    return res


async def get_paper_info_by_id(
    id: str, id_type: Literal["paper_id", "id", "hash"] = "id",
    categories: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE,
):
    res = await get_paper_info_by_ids(
        [id], id_type, categories, date_range_start, date_range_end
    )
    return res[0] if res else None


class QueryConfigurationArxiv(BaseModel):
    refine_query: bool = True
    rerank: bool = True
    # title_bm25_share: float = TITLE_BM25_SHARE
    # abstract_bm25_share: float = ABSTRACT_BM25_SHARE
    # abstract_vector_share: float = ABSTRACT_VECTOR_SHARE
    # introduction_bm25_share: float = INTRODUCTION_BM25_SHARE
    # introduction_vector_share: float = INTRODUCTION_VECTOR_SHARE
    title_bm25_weight: float = TITLE_BM25_WEIGHT
    abstract_bm25_weight: float = ABSTRACT_BM25_WEIGHT
    abstract_vector_weight: float = ABSTRACT_VECTOR_WEIGHT
    introduction_bm25_weight: float = INTRODUCTION_BM25_WEIGHT
    introduction_vector_weight: float = INTRODUCTION_VECTOR_WEIGHT
    reference_weight: float = REFERENCE_WEIGHT
    date_weight: float = DATE_WEIGHT
    categories: Optional[list[str]] = None
    date_range_start: int = MIN_DATE_RANGE
    date_range_end: int = MAX_DATE_RANGE
    refresh: bool = False
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "refine_query": True,
                "rerank": True,
                # "title_bm25_share": TITLE_BM25_SHARE,
                # "abstract_bm25_share": ABSTRACT_BM25_SHARE,
                # "abstract_vector_share": ABSTRACT_VECTOR_SHARE,
                # "introduction_bm25_share": INTRODUCTION_BM25_SHARE,
                # "introduction_vector_share": INTRODUCTION_VECTOR_SHARE,
                "title_bm25_weight": TITLE_BM25_WEIGHT,
                "abstract_bm25_weight": ABSTRACT_BM25_WEIGHT,
                "abstract_vector_weight": ABSTRACT_VECTOR_WEIGHT,
                "introduction_bm25_weight": INTRODUCTION_BM25_WEIGHT,
                "introduction_vector_weight": INTRODUCTION_VECTOR_WEIGHT,
                "reference_weight": REFERENCE_WEIGHT,
                "date_weight": DATE_WEIGHT,
                "categories": ["cs.AI", "cs.LG"],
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


def pack_resp_for_agent(res):
    # agent_resp = '\n\n'.join([f"## {row['title']}\nAbstract: {row['abstract']}\nIntroduction: {row['introduction']}\nURL: {row['url']}" for row in m_res_final]) if m_res_final else 'No papers matched.'
    # print(agent_resp)
    # if agent_request:
    #     return agent_resp
    for row in res:
        for key in row:
            if key not in ['paper_id', 'authors', 'url', 'abstract', 'categories', 'hash']:
                del row[key]
        row['url'] = f"https://arxiv.org/abs/{row['paper_id']}"
    return res


async def query_arxiv(topic, max_results=MAX_RESULTS, config=QueryConfigurationArxiv()):
    print("QUERY ARXIV: Input ================================================")
    print(topic, max_results, config)

    # If config is a dict, create a new QueryConfigurationArxiv object with dict values overriding defaults
    # Tips: if config is a dict, this may be a agent request
    agent_request = False
    if isinstance(config, dict):
        config = QueryConfigurationArxiv(**config)
        print('🤖  Call from agent request.')
        agent_request = True
    print("Converted config: ", config)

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
            return pack_resp_for_agent(query_cache[0]['result'])
        else:
            print(f"🔍 Query cache miss: {query_cache_key}")

    m_res_final = [] # Initialize final results lists
    raw_res_final = [] # Intermediate data storage for search results

    tp_resp = None
    # if topic is parsed and ready
    if isinstance(topic, dict) and ('sentences' in topic or 'keywords' in topic):
        tp_resp = {
            "sentences": topic['sentences'] if 'sentences' in topic else [],
            "keywords": topic['keywords'] if 'keywords' in topic else []
        }
    # if topic is a wrong format
    if not isinstance(topic, str):
        topic = json.dumps(topic).replace('"', ' ').replace('{', ' ').replace('}', ' ').strip()
    # if topic is not ready
    if not tp_resp:
        tp_resp = {"sentences": [topic], "keywords": [topic]}
        if config.refine_query:
            print("> Refining query...")
            try:
                refined_resp = await refine_query(topic)
                assert isinstance(refined_resp, dict) and 'sentences' in refined_resp and 'keywords' in refined_resp
                tp_resp = refined_resp
            except Exception as e:
                print(f"Error refining query: {e}")
                print("Failed to refine query, using original topic.")
    tp_resp["sentences"] = tp_resp["sentences"][:MAX_SUBQUERY_COUNT]
    tp_resp["keywords"] = tp_resp["keywords"][:MAX_SUBQUERY_COUNT]
    print('Parsed query: ', tp_resp)

    tasks_to_run = []
    current_task_idx = 0

    if config.title_bm25_weight > 0 and tp_resp['keywords']:
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp, tempalte_bm25_search_ts_arxiv_title,
            ARXIV_TABLE_NAME, is_arxiv=True
        )))
        current_task_idx += 1
    if config.abstract_bm25_weight > 0 and tp_resp['keywords']:
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp, tempalte_bm25_search_ts_arxiv_abstract,
            ARXIV_TABLE_NAME, is_arxiv=True
        )))
        current_task_idx += 1
    if config.introduction_bm25_weight > 0 and tp_resp['keywords']:
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp, tempalte_bm25_search_ts_arxiv_introduction,
            ARXIV_SECTION_TABLE_NAME, is_arxiv=True
        )))
        current_task_idx += 1
    if config.abstract_vector_weight > 0 and tp_resp['sentences']:
        tasks_to_run.append(asyncio.create_task(_perform_embedding_search(
            tp_resp, tempalte_vector_search_ts_arxiv_abstract,
            ARXIV_ABSTRACT_EMBED_TABLE_NAME, is_arxiv=True
        )))
        current_task_idx += 1
    if config.introduction_vector_weight > 0 and tp_resp['sentences']:
        tasks_to_run.append(asyncio.create_task(_perform_embedding_search(
            tp_resp, tempalte_vector_search_ts_arxiv_introduction,
            ARXIV_SECTION_EMBED_TABLE_NAME, is_arxiv=True
        )))
        current_task_idx += 1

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

    m_res_intermediate = []
    if merged_text_results.values():
        print("> Enrich results and filter by conditions...")
        m_res_intermediate = await get_paper_info_by_ids(
            [row['id'] for row in merged_text_results.values()],
            categories=config.categories,
            date_range_start=config.date_range_start,
            date_range_end=config.date_range_end
        )

    if m_res_intermediate:
        print("> Fuse Score...")
        for row in m_res_intermediate:
            row['title_bm25_score'] = merged_text_results[row['id']]['title_bm25_score']
            row['abstract_bm25_score'] = merged_text_results[row['id']]['abstract_bm25_score']
            row['introduction_bm25_score'] = merged_text_results[row['id']]['introduction_bm25_score']
            row['abstract_vector_distance'] = merged_text_results[row['id']]['abstract_vector_distance']
            row['abstract_vector_similarity'] = merged_text_results[row['id']]['abstract_vector_similarity']
            row['introduction_vector_distance'] = merged_text_results[row['id']]['introduction_vector_distance']
            row['introduction_vector_similarity'] = merged_text_results[row['id']]['introduction_vector_similarity']
            row['citation_score'] = min(1, (row['citation_count'] or 0) / MAX_CITATION_COUNT)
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
        m_res_intermediate = m_res_intermediate[:min(MAX_RERANK_INPUT_LEN, max_results * 10)]

    # Rerank
    rerank_success = False
    if config.rerank and m_res_intermediate:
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
    m_res_final = sorted(m_res_intermediate, key=lambda x: x['rank_score'], reverse=True)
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
        try:
            await execute_query(cache_sql, cache_values)
        except Exception as e:
            print(f"Error: {e}")
    else: # No text results from fusion
        m_res_final = []

    if agent_request:
        m_res_final = pack_resp_for_agent(m_res_final)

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
                max_results = int(params.get('max_results', MAX_RESULTS))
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
                description=f"""
                """,
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        'topic': {
                            'type': 'object',
                            'description': 'The search topic or keywords.',
                            'properties': {
                                'sentences': {
                                    'type': 'array',
                                    'items': {'type': 'string'},
                                    'description': 'Sentences to describe the search topic, maximum is 3.',
                                },
                                'keywords': {
                                    'type': 'array',
                                    'items': {'type': 'string'},
                                    'description': 'Keywords related to the search topic, maximum is 3.',
                                },
                            },
                        },
                        'max_results': {
                            'type': 'integer',
                            'description': 'The maximum number of results to return, maximum is 50, default is 20.',
                        },
                        'config': {
                            'type': 'object',
                            'description': 'The options for the search.',
                            'properties': {
                                'title_bm25_weight': {
                                    'type': 'number',
                                    'description': 'The weight of the title BM25 score to sort the results, default is 0.2, maximum is 1, use 0 to disable this source.',
                                },
                                'abstract_bm25_weight': {
                                    'type': 'number',
                                    'description': 'The weight of the abstract BM25 score to sort the results, default is 0.1, maximum is 1, use 0 to disable this source.',
                                },
                                'introduction_bm25_weight': {
                                    'type': 'number',
                                    'description': 'The weight of the introduction BM25 score to sort the results, default is 0.1, maximum is 1, use 0 to disable this source.',
                                },
                                'abstract_vector_weight': {
                                    'type': 'number',
                                    'description': 'The weight of the abstract vector score to sort the results, default is 0.2, maximum is 1, use 0 to disable this source.',
                                },
                                'introduction_vector_weight': {
                                    'type': 'number',
                                    'description': 'The weight of the introduction vector score to sort the results, default is 0.2, maximum is 1, use 0 to disable this source.',
                                },
                                'reference_weight': {
                                    'type': 'number',
                                    'description': 'The weight of the reference score to sort the results, default is 0.1, maximum is 1, for weight score only, not related to data source.',
                                },
                                'date_weight': {
                                    'type': 'number',
                                    'description': 'The weight of the date score to sort the results, default is 0.1, maximum is 1, for weight score only, not related to data source.',
                                },
                                'categories': {
                                    'type': 'array',
                                    'items': {'type': 'string'},
                                    'description': 'The categories to filter the results, like ["cs.AI", "cs.LG"], default is `null` means no filter.',
                                },
                                'date_range_start': {
                                    'type': 'integer',
                                    'description': 'The start year and month (in format YYYYMM) to filter the results, default is `null` means no filter.',
                                },
                                'date_range_end': {
                                    'type': 'integer',
                                    'description': 'The end year and month (in format YYYYMM) to filter the results, default is `null` means no filter.',
                                },
                            },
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


async def handle_llm_input(input_data: str, streaming=False, session_id: str = None):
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
        return handle_llm_input_stream(input_data, session_id)
    else:
        # Use chat.send_message for non-streaming mode
        chat = get_or_create_chat(session_id)
        response = chat.send_message(input_data)
        text = getattr(response, 'text', '') or ''
        # Note: tool call results are embedded in response.history; keep simple text for now
        return [{"text": text, "kind": "text"}] if text else [{"text": 'Something went wrong. Please try again.', "kind": "text"}]


async def handle_llm_input_stream(input_data: str, session_id: str = None):
    """Handle LLM input with streaming support using chat.send_message_stream"""
    chat = get_or_create_chat(session_id)
    # Wrap sync iterator into async generator to keep interface stable
    for chunk in chat.send_message_stream(input_data):
        yield [{"text": chunk.text or '', "kind": "text", "streaming": True}]
    # Send a final marker with streaming=False so the consumer can close
    yield [{"text": "", "kind": "text", "streaming": False}]


# Shared helpers
def parse_request(context: RequestContext):
    """Parse RequestContext into (input_text, input_data, is_streaming, session_id)."""
    input_text, input_data = None, None
    is_streaming = False
    session_id = None

    # Get session ID from context_id (conversation context) or task_id
    session_id = context.context_id or context.task_id

    # Check if this is a streaming request by examining configuration
    config = context.configuration
    if config and config.accepted_output_modes:
        # If client accepts streaming modes, it's likely a streaming request
        streaming_modes = ['text/stream', 'application/stream', 'text/plain+stream']
        is_streaming = any(mode in config.accepted_output_modes for mode in streaming_modes)

    # Also check metadata for streaming hints
    metadata = context.metadata
    if metadata and 'streaming' in metadata:
        is_streaming = metadata.get('streaming', False)

    # Print user parts for debugging consistency with previous behavior
    print(f'[USER]: streaming={is_streaming}, session_id={session_id}')
    print(context.message.parts)
    for part in context.message.parts:
        if part.root.kind == "data":
            input_data = part.root.data
            break
        elif part.root.kind == "text":
            input_text = part.root.text
            break
    return input_text, input_data, is_streaming, session_id


async def process_text_sync(input_text: str, session_id: str = None) -> list:
    """Process text input in non-streaming mode and return list payload."""
    return await handle_llm_input(input_text, streaming=False, session_id=session_id)


async def process_data_sync(input_data) -> list:
    """Process data input in non-streaming mode and return list payload."""
    return await handle_data_input(input_data)


def iter_text_stream(input_text: str, session_id: str = None):
    """Return async iterator over streaming chunks for text input."""
    return handle_llm_input_stream(input_text, session_id)


# --8<-- [start:ArxivAgent]
class ArxivAgent:
    """Arxiv Agent."""
    async def invoke(self, context: RequestContext):
        input_text, input_data, is_streaming, session_id = parse_request(context)

        if input_data is not None:
            # Data requests are always non-streaming
            result = await process_data_sync(input_data)
            yield result
            return

        if input_text is not None:
            if is_streaming:
                # Use streaming mode for text requests when client requests it
                async for chunk in iter_text_stream(input_text, session_id):
                    yield chunk
            else:
                # Use non-streaming mode for text requests when client doesn't request streaming
                result = await process_text_sync(input_text, session_id)
                yield result
            return

        error_result = [{"data": {"error": "No valid input data found"}, "kind": "data"}]
        yield error_result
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
        # Use the agent's invoke method which handles streaming
        async for chunk in self.agent.invoke(context):
            await event_queue.enqueue_event(new_agent_parts_message(chunk))
    # --8<-- [end:ArxivAgentExecutor_execute]

    # --8<-- [start:ArxivAgentExecutor_cancel]
    async def cancel(
        self, context: RequestContext, event_queue: EventQueue
    ) -> None:
        raise Exception('cancel not supported')
    # --8<-- [end:ArxivAgentExecutor_cancel]


async def query_arxiv_tool(
    topic_descriptions: list[str],
    topic_keywords: list[str],
    max_results: int = MAX_RESULTS,
    title_bm25_weight: float = TITLE_BM25_WEIGHT,
    abstract_bm25_weight: float = ABSTRACT_BM25_WEIGHT,
    introduction_bm25_weight: float = INTRODUCTION_BM25_WEIGHT,
    abstract_vector_weight: float = ABSTRACT_VECTOR_WEIGHT,
    introduction_vector_weight: float = INTRODUCTION_VECTOR_WEIGHT,
    reference_weight: float = REFERENCE_WEIGHT,
    date_weight: float = DATE_WEIGHT,
    categories: Optional[list[str]] = None,
    date_range_start: int = MIN_DATE_RANGE,
    date_range_end: int = MAX_DATE_RANGE):
    """
    Query arxiv papers by related `topic_descriptions` and `topic_keywords`.

    This function will use embedding vector to match the `topic_descriptions`.
    This function will use BM25 to match the `topic_keywords`.

    Generate a list of short descriptions and keywords based on user queries. These short descriptions help describe and expand the user's question and will be used as sources for embedding to assist AI models in retrieving relevant documents from the knowledge base via RAG. The keyword list will be used for BM25 searches to find related documents in the BM25 index of the knowledge base. Only need to provide relevant outputs based on your understanding, without reviewing the topic itself, and maximize your efforts to help users with information extraction. You might need to think divergently and provide some potential keywords and phrases to enrich the content needed to answer this question as thoroughly as possible. Short descriptions and keywords are ranked by thematic relevance, with more relevant or important ones listed first. Return the most important 3 description items and 3 keywords in English.

    Args:
        - topic_descriptions: List, items is string, descriptions to describe the search topic (e.g., ["machine learning", "CUDA programming"]), maximum is 3.
        - topic_keywords: List, items is string, keywords related to the search topic (e.g., ["ai", "CUDA"]), maximum is 3.
        - max_results: Integer, maximum number of results to return (default: 20, max: 50).
        - title_bm25_weight: Float, weight for title BM25 scoring (default: 0.2, maximum is 1, use 0 to disable this source).
        - abstract_bm25_weight: Float, weight for abstract BM25 scoring (default: 0.1, maximum is 1, use 0 to disable this source).
        - introduction_bm25_weight: Float, weight for introduction BM25 scoring (default: 0.1, maximum is 1, use 0 to disable this source).
        - abstract_vector_weight: Float, weight for abstract vector scoring (default: 0.2, maximum is 1, use 0 to disable this source).
        - introduction_vector_weight: Float, weight for introduction vector scoring (default: 0.2, maximum is 1, use 0 to disable this source).
        - reference_weight: Float, weight for citation count scoring, higher citation count has higher score (default: 0.1, maximum is 1).
        - date_weight: Float, weight for publication date scoring, latest papers have higher score (default: 0.1, maximum is 1).
        - categories: List, items is string, categories to filter, e.g. ["cs.AI", "cs.LG"] (default is `null` means no category filter).
        - date_range_start: The start year and month (in format YYYYMM) to filter the results, default is `null` means no filter, default is no filter.
        - date_range_end: The end year and month (in format YYYYMM) to filter the results, default is `null` means no filter, default is no filter.

    Tip:
        - You DO NOT need to use all the index sources (title_bm25_weight, abstract_bm25_weight, introduction_bm25_weight, abstract_vector_weight, introduction_vector_weight), you can use some of them or all of them. Try your best to help users with information extraction.
        - You DO NOT need to use all parameters and filters, you can use some of them or all of them. Try your best to help users find the most relevant papers.

    Returns:
        List, items is dictionary, paper metadata.

    Example 1:
        - topic_descriptions: ["CUDA is a parallel computing platform and programming model created by NVIDIA."]
        - topic_keywords: ["CUDA", "NVIDIA", "GPU"]
        - max_results: 20
        - title_bm25_weight: 0.2
        - abstract_bm25_weight: 0.1
        - introduction_bm25_weight: 0.1
        - abstract_vector_weight: 0.3
        - introduction_vector_weight: 0.3

    Example 2:
        - topic_descriptions: []
        - topic_keywords: ["CUDA", "GPU", "Parallel Computing"]
        - max_results: 20
        - title_bm25_weight: 0.8
        - abstract_bm25_weight: 0.1
        - introduction_bm25_weight: 0.1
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
        date_range_start=date_range_start,
        date_range_end=date_range_end,
    )

    # Run the async function
    try:
        return await query_arxiv({
            "sentences": topic_descriptions if topic_descriptions else [],
            "keywords": topic_keywords if topic_keywords else []
        }, max_results=max_results, config=config)
    except Exception as e:
        print(f"⚠️  Error querying arxiv: {e}")
        return []


register_tool(query_arxiv_tool)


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
    "TITLE_BM25_WEIGHT",
    "ABSTRACT_BM25_WEIGHT",
    "ABSTRACT_VECTOR_WEIGHT",
    "INTRODUCTION_BM25_WEIGHT",
    "INTRODUCTION_VECTOR_WEIGHT",
    "REFERENCE_WEIGHT",
    "DATE_WEIGHT",
    "query_arxiv",
    "QueryConfigurationArxiv",
    "get_arxiv_meta_by_paper_id",
    "get_arxiv_meta_by_hash",
    "get_arxiv_markdown_by_hash",
    "ArxivAgentExecutor",
]
