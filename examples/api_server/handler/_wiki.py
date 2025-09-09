import asyncio

from .db import SUB_QUERY_COUNT, escape_bm25_query_simple
from pydantic import BaseModel
from pydantic import ConfigDict
from typing import Literal
from ._image import tempalte_vector_search_is_pd12m
from ._shared import MAX_DISTANCE, MAX_SCORE
from .handler import (
    refine_query,
    perform_embedding_search as _perform_embedding_search,
    perform_bm25_search as _perform_bm25_search,
    perform_img_search as _perform_img_search,
    rerank,
    chunk_by_sentence,
)

TABLE_NAME = "ts_wikipedia_en_embed"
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


def tempalte_vector_search_ts_ms_marco(table_name: str, e: any) -> tuple:
    sql = f"""SELECT id, item_id, answers, query, passage_text, is_selected, url, query_id, query_type, well_formed_answers, passage_id,
        (vector <=> %s::vector) as distance,
        ((2 - (vector <=> %s::vector)) / 2) as similarity
        FROM {table_name} order by (vector <=> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = (e, e, e, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_bm25_search_ts_ms_marco(table_name: str, b: any) -> tuple:
    b = escape_bm25_query_simple(b)
    sql = f"""SELECT id, item_id, answers, query, passage_text, is_selected, url, query_id, query_type, passage_id,
        well_formed_answers, paradedb.score(passage_text) as score
        FROM {table_name} WHERE passage_text @@@ %s
        ORDER BY score DESC OFFSET %s LIMIT %s"""
    values = (b, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_vector_search_ts_wikipedia_en_embed(table_name: str, e: any) -> tuple:
    sql = f"""SELECT id, title, url, snapshot, source_id, chunk_index, chunk_text,
        (vector <=> %s::vector) as distance,
        ((2 - (vector <=> %s::vector)) / 2) as similarity
        FROM {table_name} ORDER BY (vector <=> %s::vector) ASC OFFSET %s LIMIT %s"""
    values = (e, e, e, 0, SUB_QUERY_COUNT)
    return sql, values


def tempalte_bm25_search_ts_wikipedia_en_embed(table_name: str, b: any) -> tuple:
    b = escape_bm25_query_simple(b)
    sql = f"""SELECT id, title, url, snapshot, source_id, chunk_index, chunk_text, paradedb.score(id) as score
        FROM {table_name} WHERE title @@@ %s or chunk_text @@@ %s
        ORDER BY score DESC OFFSET %s LIMIT %s"""
    values = (b, b, 0, SUB_QUERY_COUNT)
    return sql, values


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
            }
        }
    )


def fusion_sort_key(result, vector_weight=0.9, bm25_weight=0.1):
    distance = result['distance'] if result['distance'] is not None else MAX_DISTANCE
    score = result['score'] if result['score'] is not None else 0
    normalized_score = score / MAX_SCORE
    normalized_distance = 1 - (distance / MAX_DISTANCE)
    fusion_score = vector_weight * normalized_distance + bm25_weight * normalized_score
    return fusion_score


async def query_wikipedia(topic, max_results=100, config=QueryConfiguration()):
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
        tasks_to_run.append(asyncio.create_task(_perform_embedding_search(
            tp_resp, tempalte_vector_search_ts_wikipedia_en_embed, TABLE_NAME
        )))
        embedding_search_task_idx = current_task_idx
        current_task_idx += 1
        tasks_to_run.append(asyncio.create_task(_perform_bm25_search(
            tp_resp, tempalte_bm25_search_ts_wikipedia_en_embed, TABLE_NAME
        )))
        bm25_search_task_idx = current_task_idx
        current_task_idx += 1

    if config.search_type in ["image", "all"]:
        tasks_to_run.append(asyncio.create_task(_perform_img_search(
            tp_resp, tempalte_vector_search_is_pd12m
        )))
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


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    asyncio.run(query_wikipedia("what is an ai model"))


__all__ = [
    "TABLE_NAME",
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
    "query_wikipedia",
]
