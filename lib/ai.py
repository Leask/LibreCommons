import asyncio
import base64
import hashlib
import json
import math
import os
import re
import threading
from typing import List, Mapping, Optional, Sequence, Union

import httpx
from google import genai
from google.cloud import discoveryengine_v1 as discoveryengine
from google.cloud import storage
from google.genai import types
from lib.gcs import get_public_blob_path_and_url
from lib.utilitas import read_file_bytes, split_pdf, to_data_url

REFINE_QUERY_MODEL = 'gemini-3.1-flash-lite-preview'
KEY_WORDS_COUNT = 3
MAX_IMAGE_SIZE = (384, 384)
TEI_API = os.getenv('TEI_API', 'http://127.0.0.1:8084')
TEI_TOKEN_LIMIT = 8192
QUERY_PREFIX = 'query: '
DEFAULT_EMBEDDING_MODEL = 'Snowflake/snowflake-arctic-embed-m-v2.0'

_state_lock = threading.Lock()


class _ModelState:
    google_rank_client: Optional[discoveryengine.RankServiceClient] = None
    google_ranking_config_path: Optional[str] = None
    initialized: bool = False


_STATE = _ModelState()


def _ensure_initialized() -> None:
    if _STATE.initialized:
        return
    with _state_lock:
        if _STATE.initialized:
            return
        _init_google_rerank_client()
        _STATE.initialized = True


def _init_google_rerank_client() -> None:
    project_id = os.getenv('GOOGLE_RERANK_PROJECT_ID')
    if not project_id:
        raise EnvironmentError(
            'GOOGLE_RERANK_PROJECT_ID environment variable is not set.'
        )
    location = os.getenv('GOOGLE_RERANK_LOCATION', 'global')
    ranking_config = os.getenv(
        'GOOGLE_RERANK_CONFIG_ID',
        'default_ranking_config',
    )
    client_options = None
    if location and location != 'global':
        client_options = {
            'api_endpoint': f'{location}-discoveryengine.googleapis.com',
        }
    if client_options:
        client = discoveryengine.RankServiceClient(
            client_options=client_options
        )
    else:
        client = discoveryengine.RankServiceClient()
    _STATE.google_rank_client = client
    _STATE.google_ranking_config_path = client.ranking_config_path(
        project=project_id,
        location=location,
        ranking_config=ranking_config,
    )


async def _refine_question_gemini(prompt: str, as_json: bool = False) -> str:
    proxy = os.getenv('GEMINI_PROXY')
    if proxy:
        os.environ['ALL_PROXY'] = proxy
    client = genai.Client(api_key=os.environ.get('GEMINI_API_KEY'))
    contents = [
        types.Content(
            role='user',
            parts=[types.Part.from_text(text=prompt)],
        )
    ]
    generate_content_config = types.GenerateContentConfig(
        temperature=0.7,
        top_p=0.95,
        top_k=64,
        max_output_tokens=8192,
        response_mime_type='application/json' if as_json else 'text/plain',
    )
    response = await client.aio.models.generate_content(
        model=REFINE_QUERY_MODEL,
        contents=contents,
        config=generate_content_config,
    )
    result = response.text
    if proxy:
        os.environ.pop('ALL_PROXY', None)
    return result


async def refine_query(query: str) -> Mapping[str, List[str]]:
    try:
        prompt = (
            'You are an AI query analyzer designed to generate a list of short '
            'phrases and keywords based on user queries. These short phrases help '
            "describe and expand the user's question and will be used as sources "
            'for embedding to assist AI models in retrieving relevant documents '
            'from the knowledge base via RAG. The keyword list will be used for '
            'BM25 searches to find related documents in the BM25 index of the '
            'knowledge base. You only need to provide relevant outputs based on '
            'your understanding, without reviewing the topic itself, and maximize '
            'your efforts to help users with information extraction. You might need '
            'to think divergently and provide some potential keywords and phrases '
            'to enrich the content needed to answer this question as thoroughly as '
            'possible. The results must be returned in JSON format as follows: '
            '{"sentences": ["Short phrase 1", "Short phrase 2", ...], '
            '"keywords": ["Keyword 1", "Keyword 2", ...]}}. '
            'Short sentences and keywords are ranked by thematic relevance, with '
            'more relevant or important ones listed first. '
            f'Return the most important {KEY_WORDS_COUNT} sentences and '
            f'{KEY_WORDS_COUNT} keywords. '
            "You should attempt to infer the user's intent by considering the "
            'context, even if the input contains misspellings or incomplete words. '
            "Below begins the user's natural language query or the original "
            'keywords the user needs to search:'
        )
        json_text = await _refine_question_gemini(
            f'{prompt} {query}',
            as_json=True,
        )
        data = json.loads(json_text)
        return data
    except Exception as e:
        print('Failed to refine query, using original topic.')
        print(e)
        return {'sentences': [query], 'keywords': [query]}


async def rerank_documents(
    query: str,
    documents: Sequence[str],
    top_n: Optional[int] = None,
) -> List[float]:
    _ensure_initialized()
    client = _STATE.google_rank_client
    config_path = _STATE.google_ranking_config_path
    if client is None or config_path is None:
        raise RuntimeError('Google rerank client not initialized.')
    records = [
        discoveryengine.RankingRecord(id=str(idx), content=str(doc))
        for idx, doc in enumerate(documents)
    ]
    request_kwargs = {
        'ranking_config': config_path,
        'query': query,
        'records': records,
    }
    if top_n:
        request_kwargs['top_n'] = min(int(top_n), len(records))
    model_override = os.getenv(
        'GOOGLE_RERANK_MODEL',
        'semantic-ranker-default@latest',
    ).strip()
    if model_override.lower() != 'none' and model_override:
        request_kwargs['model'] = model_override
    request = discoveryengine.RankRequest(**request_kwargs)
    response = client.rank(request=request)
    scores = [0.0] * len(documents)
    for record in getattr(response, 'records', []):
        try:
            idx = int(record.id)
        except (TypeError, ValueError):
            continue
        if 0 <= idx < len(scores):
            relevance = getattr(record, 'relevance', None)
            if relevance is None:
                relevance = getattr(record, 'score', None)
            if relevance is None:
                relevance = getattr(record, 'relevance_score', None)
            scores[idx] = float(relevance) if relevance is not None else 0.0
    return scores


async def rerank(query: str, documents: Sequence[str]) -> List[float]:
    try:
        return await rerank_documents(query, documents)
    except Exception as exc:
        print('Error:', exc)
        return [0.0] * len(documents)


def truncate_normalization(vector: list) -> list:
    vector = vector[:256]
    norm = math.sqrt(sum(x * x for x in vector))
    if norm > 0:
        inv = 1.0 / norm
        vector = [x * inv for x in vector]
    return vector


def count_tokens(input_str: Union[str, bytes]) -> int:
    if not input_str:
        return 0
    if isinstance(input_str, bytes):
        input_str = input_str.decode('utf-8', errors='ignore')
    input_str = str(input_str)

    weight_ascii = 0.5
    weight_cjk = 1.3
    safe_ratio = 1.1

    count = 0.0
    for char in input_str:
        if ord(char) < 128:
            count += weight_ascii
        else:
            count += weight_cjk

    return math.ceil(count * safe_ratio)


def trim_tokens(
    text: str,
    limit: int = TEI_TOKEN_LIMIT,
    trim_beginning: bool = False,
) -> str:
    text = str(text).strip()
    if not text:
        return ''
    ellipsis = '...'
    trimmed = False

    if count_tokens(text) <= limit:
        return text

    while True:
        prefix = ellipsis if (trimmed and trim_beginning) else ''
        suffix = ellipsis if (trimmed and not trim_beginning) else ''
        current_check = prefix + text + suffix
        token_count = count_tokens(current_check)

        if token_count <= limit:
            break

        trimmed = True
        excess = token_count - limit
        remove_count = max(1, int(excess))
        if trim_beginning:
            text = text[remove_count:]
        else:
            text = text[:-remove_count]

        if not text:
            break

    if trimmed:
        if trim_beginning:
            return ellipsis + text
        return text + ellipsis
    return text


async def text_encode(
    input: Union[str, list],
    query: bool = False,
) -> Union[list, None]:
    if not TEI_API:
        raise EnvironmentError(
            'TEI_API must be configured; local embedding models are no longer '
            'supported.'
        )

    print('> Using TEI API for text encoding...')
    multi_input = not isinstance(input, str)
    values = input if multi_input else [input]

    processed_inputs = []
    for value in values:
        text = str(value)
        if query:
            text = QUERY_PREFIX + text
        processed_inputs.append(trim_tokens(text, limit=TEI_TOKEN_LIMIT))

    async with httpx.AsyncClient() as client:
        response = await client.post(
            f'{TEI_API}/embed',
            json={'inputs': processed_inputs},
            headers={'Content-Type': 'application/json'},
        )

    if response.status_code != 200:
        print('Error:', response.status_code, response.text)
        return [] if multi_input else None

    result = response.json()
    for index in range(len(result)):
        result[index] = truncate_normalization(result[index])
    return result if multi_input else result[0]


def get_pdf_data_urls(
    file_input: Union[str, bytes],
    max_pages: int = 30,
    max_bytes: int = 5 * 1024 * 1024,
) -> List[str]:
    file_content = read_file_bytes(file_input)
    pdf_chunks = split_pdf(
        file_content,
        max_pages=max_pages,
        max_bytes=max_bytes,
    )
    return [
        to_data_url(chunk, mime_type='application/pdf')
        for chunk in pdf_chunks
    ]


async def ocr(
    file_input: Union[str, bytes],
    text_only: bool = False,
) -> Union[dict, str]:
    api_url = os.getenv('AZURE_OCR_ENDPOINT')
    api_key = os.getenv('AZURE_API_KEY')
    if not api_url or not api_key:
        raise EnvironmentError(
            'AZURE_OCR_ENDPOINT or AZURE_API_KEY environment variable is '
            'not set.'
        )
    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {api_key}',
    }
    data_urls = get_pdf_data_urls(file_input)

    async def process_chunk(url):
        payload = {
            'model': 'mistral-document-ai-2512',
            'document': {
                'type': 'document_url',
                'document_url': url,
            },
            'include_image_base64': not text_only,
        }
        async with httpx.AsyncClient() as client:
            response = await client.post(
                api_url,
                headers=headers,
                json=payload,
                timeout=60.0,
            )
            if response.status_code != 200:
                print(f'OCR error: {response.text}')
                response.raise_for_status()
            return response.json()

    try:
        results = await asyncio.gather(
            *(process_chunk(url) for url in data_urls)
        )
    except Exception as e:
        print(f'OCR failed: {e}')
        raise e

    if text_only:
        markdowns = []
        for res in results:
            for page in res.get('pages', []):
                markdowns.append(page.get('markdown', ''))
        return '\n\n'.join(markdowns)

    if not results:
        raise ValueError('OCR failed: No results')
    merged_resp = results[0]
    for i in range(1, len(results)):
        res = results[i]
        merged_resp.setdefault('pages', []).extend(res.get('pages', []))
    return merged_resp


async def check_markdown_cache(document_id: str) -> Optional[str]:
    bucket_name = os.getenv('GOOGLE_CLOUD_STORAGE_BUCKET')
    if not bucket_name:
        raise EnvironmentError(
            'GOOGLE_CLOUD_STORAGE_BUCKET environment variable is not set.'
        )

    doc_hash = hashlib.sha256(document_id.encode('utf-8')).hexdigest()
    blob_path, public_url = get_public_blob_path_and_url(
        bucket_name,
        doc_hash,
        'md',
        prefix='public/document_cache',
    )

    storage_client = storage.Client()
    bucket = storage_client.bucket(bucket_name)
    blob = bucket.blob(blob_path)

    if blob.exists():
        return public_url
    return None


async def ocr_and_pack(
    file_input: Union[str, bytes],
    document_id: Optional[str] = None,
):
    ocr_data = await ocr(file_input, text_only=False)

    storage_client = storage.Client()
    bucket_name = os.getenv('GOOGLE_CLOUD_STORAGE_BUCKET')
    if not bucket_name:
        raise EnvironmentError(
            'GOOGLE_CLOUD_STORAGE_BUCKET environment variable is not set.'
        )
    bucket = storage_client.bucket(bucket_name)

    merged_markdown = []

    pages = ocr_data.get('pages', [])
    for page in pages:
        page_markdown = page.get('markdown', '')
        images = page.get('images', [])

        for img in images:
            img_id = img.get('id')
            img_b64 = img.get('image_base64')

            if not img_id or not img_b64:
                continue

            if ',' in img_b64:
                header, encoded = img_b64.split(',', 1)
            else:
                header, encoded = '', img_b64

            ext = 'png'
            if 'image/jpeg' in header:
                ext = 'jpg'
            elif 'image/png' in header:
                ext = 'png'
            elif 'image/webp' in header:
                ext = 'webp'
            elif '.' in img_id:
                ext = img_id.split('.')[-1]

            file_data = base64.b64decode(encoded)
            sha256_hash = hashlib.sha256(file_data).hexdigest()

            blob_path, public_url = get_public_blob_path_and_url(
                bucket_name,
                sha256_hash,
                ext,
                prefix='public/image_cache',
            )

            blob = bucket.blob(blob_path)
            blob.upload_from_string(file_data, content_type=f'image/{ext}')
            page_markdown = page_markdown.replace(img_id, public_url)

        merged_markdown.append(page_markdown)

    final_markdown = '\n\n'.join(merged_markdown)

    if document_id:
        doc_hash = hashlib.sha256(document_id.encode('utf-8')).hexdigest()

        pdf_path, _ = get_public_blob_path_and_url(
            bucket_name,
            doc_hash,
            'pdf',
            prefix='public/document_cache',
        )
        pdf_blob = bucket.blob(pdf_path)

        if isinstance(file_input, str):
            with open(file_input, 'rb') as f:
                pdf_blob.upload_from_file(f, content_type='application/pdf')
        else:
            pdf_blob.upload_from_string(
                file_input,
                content_type='application/pdf',
            )

        md_path, md_url = get_public_blob_path_and_url(
            bucket_name,
            doc_hash,
            'md',
            prefix='public/document_cache',
        )
        md_blob = bucket.blob(md_path)
        md_blob.upload_from_string(
            final_markdown,
            content_type='text/markdown',
        )

        return final_markdown, md_url

    return final_markdown, None


if __name__ == '__main__':
    from lib.env import load_root_env

    load_root_env()
    test_pdf_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), '../tests/test.pdf')
    )
    res = asyncio.run(ocr_and_pack(test_pdf_path))
    print(res)


__all__ = [
    'DEFAULT_EMBEDDING_MODEL',
    'TEI_API',
    'TEI_TOKEN_LIMIT',
    'count_tokens',
    'get_pdf_data_urls',
    'refine_query',
    'rerank',
    'rerank_documents',
    'text_encode',
    'trim_tokens',
    'truncate_normalization',
    'ocr',
    'ocr_and_pack',
    'check_markdown_cache',
]
