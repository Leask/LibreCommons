import asyncio
import functools
import nltk
import os
import time
import aiohttp
import re
import unicodedata
import httpx
import json

from uuid import UUID
from collections.abc import Mapping
from typing import Literal, Union
from a2a.server.agent_execution import RequestContext

from . import models
from .db import execute_query

CACHE_VERSION = "1.0.7"
MAX_DISTANCE = 2
MAX_SCORE = 10
MAX_AUTHORS_AND_ORGS = 10
MAX_RESULTS = 20
TEI_API = os.getenv("TEI_API", "http://127.0.0.1:8084")

nltk_initialized = False


IdentifierSource = Literal['arxiv', 'pubmed']
IdentifierType = Literal['id', 'hash', 'paper_id', 'pmid', 'pmcid', 'doi']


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
    try:
        return await models.refine_query(query)
    except Exception as exc:
        print("Error refining query:", exc)
        return {}


async def text_encode(input: list) -> list:
    if not TEI_API:
        raise EnvironmentError(
            "TEI_API must be configured; local embedding models are no longer supported."
        )
    headers = {"Content-Type": "application/json"}
    print("> Using TEI API for text encoding...")
    data = {"inputs": input}
    async with aiohttp.ClientSession() as session:
        async with session.post(f"{TEI_API}/embed", json=data, headers=headers) as response:
            if response.status == 200:
                result = await response.json()
                # trim to 256 dimensions by default
                for i in range(len(result)):
                    result[i] = result[i][:256]
                return result
            print("Error:", response.status, await response.text())
            return []


@timeit
async def perform_embedding_search(
    tp_resp, v_search_tmpl_builder, table_name, ext_args={},
):
    """Performs embedding search asynchronously."""
    print("> Embedding vector search...")
    eb_resp = await text_encode(tp_resp["sentences"])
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
    tp_resp, bm25_search_tmpl_builder, table_name, ext_args={},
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
async def rerank(query, documents):  # max_results is not used, keep for future use
    try:
        return await models.rerank_documents(query, documents)
    except Exception as exc:
        print("Error:", exc)
        return [0] * len(documents)


def chunk_by_sentence(document):
    init_nltk()
    return nltk.sent_tokenize(document)


def template_upsert_query_cache(query: any, result: any) -> tuple:
    sql = f"""INSERT INTO sc_query_cache (query, result, touched_at) VALUES (%s, %s::jsonb, NOW())
        ON CONFLICT (query) DO UPDATE SET result = EXCLUDED.result, touched_at = NOW()"""
    return sql, (pack_query_key(query), json.dumps(result))


def template_get_query_cache(query: any) -> tuple:
    sql = f"""SELECT result FROM sc_query_cache WHERE query = %s AND touched_at > NOW() - INTERVAL '1 week'"""
    return sql, (pack_query_key(query),)


def query_cache(query_key: dict, pack_func=None):
    cache_sql, cache_values = template_get_query_cache(query_key)
    result = execute_query(cache_sql, cache_values)
    if result:
        print(f"🔍 Query cache hit: {query_key}")
        data = result[0]['result']
        if pack_func:
            return pack_resp_for_agent(data, pack_func)
        return data
    else:
        print(f"🔍 Query cache miss: {query_key}")
        return None


def upsert_cache(query_key: dict, result: any, debug=False):
    print("🔍 Update query cache for: ", query_key)
    if debug:
        print("[DEBUG] Final results payload:")
        print(json.dumps(result, indent=2))
    cache_sql, cache_values = template_upsert_query_cache(query_key, result)
    try:
        execute_query(cache_sql, cache_values)
    except Exception as e:
        print(f"Error: {e}")


def normalize_identifier(
        source: IdentifierSource,
        id_type: IdentifierType,
        id_value: str
) -> Union[str, int]:
    if id_type == 'id':
        return int(id_value)
    if (id_type == 'hash' and source == 'arxiv') \
            or id_type in ('paper_id', 'pmid', 'pmcid', 'doi'):
        return str(id_value).strip()
    if id_type == 'hash' and source == 'pubmed':
        return UUID(str(id_value))
    raise ValueError(f"Unsupported id_type: {id_type}")


def parse_identifier(identifier: str) -> tuple[IdentifierSource, IdentifierType, str]:
    if not identifier:
        raise ValueError('Identifier must be non-empty')
    parts = identifier.split(':', 2)
    if len(parts) != 3:
        raise ValueError('Identifier must follow source:id_type:value format')
    source, id_type, value = parts
    source = source.lower()
    id_type = id_type.lower()
    value = value.strip()
    if not value:
        raise ValueError('Identifier value must be non-empty')
    if source == 'arxiv':
        valid_types = ['hash', 'id', 'paper_id']
    elif source == 'pubmed':
        valid_types = ['id', 'pmid', 'pmcid', 'hash', 'doi']
    else:
        raise ValueError(f'Unsupported identifier source: {source}')
    if id_type not in valid_types:
        raise ValueError(
            f'Unsupported identifier type {id_type!r} for source {source!r}'
        )
    return source, id_type, normalize_identifier(source, id_type, value)


def pack_query_key(query: any) -> str:
    return f"CACHE_VERSION:{CACHE_VERSION} > {json.dumps(query, sort_keys=True).strip().lower()}"


def unaccent(text: str) -> str:
    # NFD = Canonical Decomposition (把重音符拆出來)
    nfkd_form = unicodedata.normalize("NFD", text or "")
    # 過濾掉類別是「Mn」(Mark, Nonspacing) 的字元 = 各種重音符號
    return "".join(c for c in nfkd_form if unicodedata.category(c) != "Mn")


def is_valid_uuid(uuid_string: str) -> bool:
    """Check if a string is a valid UUID format."""
    if not uuid_string:
        return False
    uuid_pattern = r'^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
    return bool(re.match(uuid_pattern, uuid_string, re.IGNORECASE))


def parse_request(context: RequestContext):
    """Parse RequestContext into (input_text, input_data, is_streaming, session_id, gemini_token)."""
    input_text, input_data = None, None
    is_streaming = False
    session_id = None
    gemini_token = None

    # Get session ID from context_id (conversation context) or task_id
    session_id = context.context_id or context.task_id

    # Validate session_id format if present
    if session_id and not is_valid_uuid(session_id):
        raise ValueError(
            f"Invalid session_id format: {session_id}. Expected UUID format.")

    # Check if this is a streaming request by examining configuration
    config = context.configuration
    streaming_modes = ["text/stream",
                       "application/stream", "text/plain+stream"]
    is_streaming = (
        config
        and config.accepted_output_modes
        and any(mode in config.accepted_output_modes for mode in streaming_modes)
    ) or (not config.blocking if (config and config.blocking is not None) else False)

    metadata = context.metadata
    if metadata and 'streaming' in metadata:
        is_streaming = metadata.get('streaming', False)

    call_context = context.call_context
    if call_context and isinstance(getattr(call_context, "state", None), dict):
        state = call_context.state
        headers = state.get("headers") or {}

        header_token = None
        header_getter = headers.get if hasattr(headers, "get") else None

        if isinstance(headers, Mapping):
            header_token = headers.get(
                "GEMINI_API_KEY") or headers.get("gemini_api_key")
            if header_token is None:
                for key, value in headers.items():
                    if isinstance(key, str) and key.lower().replace('-', '_') == "gemini_api_key":
                        header_token = value
                        break
        elif callable(header_getter):
            header_token = header_getter(
                "GEMINI_API_KEY") or header_getter("gemini_api_key")

        if isinstance(header_token, (list, tuple)):
            header_token = header_token[0] if header_token else None

        if isinstance(header_token, str):
            header_token = header_token.strip() or None

        if header_token:
            gemini_token = header_token

    if not gemini_token:
        env_token = os.getenv("GEMINI_API_KEY")
        if isinstance(env_token, str):
            env_token = env_token.strip() or None
        gemini_token = env_token

    print(f'[USER]: streaming={is_streaming}, session_id={session_id}')
    for part in context.message.parts:
        if part.root.kind == "data":
            input_data = part.root.data
            break
        if part.root.kind == "text":
            input_text = part.root.text
            break
    return input_text, input_data, is_streaming, session_id, gemini_token


async def url_exists(url: str) -> bool:
    async with httpx.AsyncClient(follow_redirects=True, timeout=5.0) as client:
        try:
            resp = await client.head(url)
            return resp.status_code == 200
        except httpx.RequestError:
            return False


async def download(url: str, timeout: float = 30.0) -> Union[str, bytes]:
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        content_type = resp.headers.get("Content-Type", "").lower()
        if "application/pdf" in content_type or "image/" in content_type or "application/octet-stream" in content_type:
            return resp.content
        return resp.text


def get_public_base_url() -> str:
    base = os.getenv('NEXT_PUBLIC_BASE_URL') or 'http://127.0.0.1:8080'
    return base.rstrip('/')


def pack_resp_for_agent(res, pack_func):
    for i in range(len(res)):
        row = pack_func(res[i])
        for key in res[i]:
            if key.endswith('_score') \
                    or key.endswith('_distance') \
                    or key.endswith('_similarity'):
                row['extended'][key] = res[i][key]
        res[i] = row
    return res


__all__ = [
    "MAX_DISTANCE",
    "MAX_AUTHORS_AND_ORGS",
    "MAX_SCORE",
    "MARKDOWN_EXPAND_ERROR",
    "TEI_API",
    "chunk_by_sentence",
    "perform_bm25_search",
    "perform_embedding_search",
    "refine_query",
    "rerank",
    "text_encode",
    "parse_identifier",
    "is_valid_uuid",
    "parse_request",
    "url_exists",
    "download",
    "unaccent",
    "get_public_base_url",
    "pack_resp_for_agent",
    "template_upsert_query_cache",
    "template_get_query_cache",
    "query_cache",
    "upsert_cache",
    "MAX_RESULTS",
]
