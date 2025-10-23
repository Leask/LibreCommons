import aiohttp
import asyncio
import functools
import nltk
import os
import time

from .db import execute_query
from .shared import (
    IMAGE_TABLE_NAME,
    MAX_DISTANCE,
    MAX_SCORE,
    SELF_HOST_MODEL_SERVER_URL_BASE,
    image_encode_sig_from_file,
)

ARXIV_QUERY_DIMENSION = 256
TEI_API = os.getenv("TEI_API", "http://127.0.0.1:8084")

nltk_initialized = False


def init_nltk():
    global nltk_initialized
    if not nltk_initialized:
        if os.environ.get('NLTK_PROXY'):
            nltk.set_proxy(os.environ['NLTK_PROXY'])
        nltk.download('punkt_tab')
        nltk_initialized = True


def timeit(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        start_time = time.perf_counter()
        if asyncio.iscoroutinefunction(func):
            async def async_wrapper():
                result = await func(*args, **kwargs)
                end_time = time.perf_counter()
                print(
                    f"Function {func.__name__!r} executed in {end_time - start_time:.4f}s")
                return result
            return async_wrapper()
        else:
            result = func(*args, **kwargs)
            end_time = time.perf_counter()
            print(
                f"Function {func.__name__!r} executed in {end_time - start_time:.4f}s")
            return result
    return wrapper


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
                return {}  # Return empty dict on error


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


@timeit
async def perform_embedding_search(
    tp_resp, v_search_tmpl_builder, table_name, ext_args={}, is_arxiv=False
):
    """Performs embedding search asynchronously."""
    print("> Embedding vector search...")
    eb_resp = await text_encode(tp_resp["sentences"], is_arxiv)
    tasks = []
    if not eb_resp:  # Handle empty response from text_encode
        print("Warning: Embedding response was empty.")
        return []
    for e in eb_resp:
        sql, values = v_search_tmpl_builder(table_name, e, **ext_args)
        tasks.append(
            asyncio.create_task(
                asyncio.to_thread(
                    execute_query, sql, values, access_mode='read'
                )
            )
        )
    e_res = await asyncio.gather(*tasks)

    # Unique embedding phrases search results
    key = None
    unique_e_res = {}
    for result_set in e_res:
        for row in result_set:
            if key is None:
                for k in row.keys():
                    if k.endswith('distance'):
                        key = k
                        break
            if key is None:
                raise ValueError(
                    "No distance key found in embedding search results.")
            result_id = row['id']
            result_distance = row[key]
            if result_id not in unique_e_res or result_distance < unique_e_res[result_id][key]:
                unique_e_res[result_id] = row
    return sorted(list(unique_e_res.values()), key=lambda x: x[key])


@timeit
async def perform_bm25_search(
    tp_resp, bm25_search_tmpl_builder, table_name, ext_args={}, is_arxiv=False
):
    """Performs BM25 search asynchronously."""
    print("> BM25 search...")
    bm25_tasks = []
    for b in tp_resp['keywords']:
        sql, values = bm25_search_tmpl_builder(table_name, b, **ext_args)
        bm25_tasks.append(
            asyncio.create_task(
                asyncio.to_thread(
                    execute_query, sql, values, access_mode='read'
                )
            )
        )
    b_res = await asyncio.gather(*bm25_tasks)

    # Unique BM25 search results
    key = None
    unique_b_res = {}
    for result_set in b_res:
        for row in result_set:
            if key is None:
                for k in row.keys():
                    if k.endswith('score'):
                        key = k
                        break
            if key is None:
                raise ValueError("No score key found in BM25 search results.")
            result_id = row['id']
            result_score = row[key]
            if result_id not in unique_b_res or result_score > unique_b_res[result_id][key]:
                unique_b_res[result_id] = row
    return sorted(
        list(unique_b_res.values()), key=lambda x: x[key], reverse=True
    )


@timeit
async def perform_img_search(tp_resp, img_search_tmpl_builder, ext_args={}):
    """Performs image search asynchronously."""
    print("> Image search...")
    # Use await
    ie_resp = await text_encode_sig(tp_resp['keywords'] + tp_resp['sentences'])
    tasks = []
    if not ie_resp:  # Handle empty response
        print("Warning: Image embedding response was empty.")
    else:
        for ir in ie_resp:
            sql, values = img_search_tmpl_builder(
                IMAGE_TABLE_NAME, ir, **ext_args
            )
        tasks.append(
            asyncio.create_task(
                asyncio.to_thread(execute_query, sql, values)
            )
        )
    is_res = await asyncio.gather(*tasks)
    return is_res


# image_encode_sig_from_file is imported from shared


@timeit
async def rerank(query, documents):  # max_results is not used, keep for future use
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
    init_nltk()
    return nltk.sent_tokenize(document)


__all__ = [
    "ARXIV_QUERY_DIMENSION",
    "IMAGE_TABLE_NAME",
    "MAX_DISTANCE",
    "MAX_SCORE",
    "SELF_HOST_MODEL_SERVER_URL_BASE",
    "TEI_API",
    "chunk_by_sentence",
    "image_encode_sig_from_file",
    "perform_bm25_search",
    "perform_embedding_search",
    "perform_img_search",
    "refine_query",
    "rerank",
    "text_encode_sig",
    "text_encode",
]
