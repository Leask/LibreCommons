import asyncio
import logging
import math
import os
from typing import List, Optional, Union

import httpx

from lib.upstream import UpstreamGateSpec, run_upstream_operation
from lib.utilitas import read_file_bytes, split_pdf, to_data_url


logger = logging.getLogger(__name__)

DEFAULT_EMBEDDING_MODEL = 'Snowflake/snowflake-arctic-embed-m-v2.0'
TEI_API = os.getenv('TEI_API', 'http://127.0.0.1:8084')
TEI_TOKEN_LIMIT = 8192
TEI_CONNECT_TIMEOUT_SECONDS = max(
    1.0,
    float(os.getenv('TEI_CONNECT_TIMEOUT_SECONDS', '5')),
)
TEI_READ_TIMEOUT_SECONDS = max(
    1.0,
    float(os.getenv('TEI_READ_TIMEOUT_SECONDS', '60')),
)
TEI_WRITE_TIMEOUT_SECONDS = max(
    1.0,
    float(os.getenv('TEI_WRITE_TIMEOUT_SECONDS', '30')),
)
TEI_POOL_TIMEOUT_SECONDS = max(
    1.0,
    float(os.getenv('TEI_POOL_TIMEOUT_SECONDS', '30')),
)
TEI_MAX_RETRY_ATTEMPTS = max(
    1,
    int(os.getenv('TEI_MAX_RETRY_ATTEMPTS', '2')),
)
QUERY_PREFIX = 'query: '


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)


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

    timeout = httpx.Timeout(
        connect=TEI_CONNECT_TIMEOUT_SECONDS,
        read=TEI_READ_TIMEOUT_SECONDS,
        write=TEI_WRITE_TIMEOUT_SECONDS,
        pool=TEI_POOL_TIMEOUT_SECONDS,
    )
    response = None
    for attempt in range(1, TEI_MAX_RETRY_ATTEMPTS + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    f'{TEI_API}/embed',
                    json={'inputs': processed_inputs},
                    headers={'Content-Type': 'application/json'},
                )
            break
        except (
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
        ) as exc:
            if attempt >= TEI_MAX_RETRY_ATTEMPTS:
                raise
            await asyncio.sleep(min(2.0, 0.5 * attempt))
            print(
                f'[TEI retry] attempt={attempt + 1}/{TEI_MAX_RETRY_ATTEMPTS} '
                f'reason={exc}',
                flush=True,
            )

    assert response is not None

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
    api_key = os.getenv('AZURE_OCR_API_KEY')
    if not api_url or not api_key:
        raise EnvironmentError(
            'AZURE_OCR_ENDPOINT or AZURE_OCR_API_KEY environment variable is '
            'not set.'
        )
    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {api_key}',
    }
    data_urls = get_pdf_data_urls(file_input)

    async def process_chunk(client, url):
        payload = {
            'model': 'mistral-document-ai-2512',
            'document': {
                'type': 'document_url',
                'document_url': url,
            },
            'include_image_base64': not text_only,
        }
        response = await run_upstream_operation(
            UpstreamGateSpec(
                'azure_ocr',
                6.0,
            ),
            lambda: client.post(
                api_url,
                headers=headers,
                json=payload,
                timeout=60.0,
            ),
        )
        if response.status_code != 200:
            print(f'OCR error: {response.text}')
            response.raise_for_status()
        return response.json()

    try:
        results = []
        async with httpx.AsyncClient() as client:
            for url in data_urls:
                results.append(await process_chunk(client, url))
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


__all__ = [
    'DEFAULT_EMBEDDING_MODEL',
    'TEI_API',
    'TEI_TOKEN_LIMIT',
    'count_tokens',
    'get_pdf_data_urls',
    'ocr',
    'text_encode',
    'trim_tokens',
    'truncate_normalization',
]
