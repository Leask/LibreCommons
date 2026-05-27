import asyncio
import logging
import math
import os
from typing import Optional, Union

import httpx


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
_tei_client: Optional[httpx.AsyncClient] = None
_tei_client_loop: Optional[asyncio.AbstractEventLoop] = None
_tei_client_lock = asyncio.Lock()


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


def _tei_timeout() -> httpx.Timeout:
    return httpx.Timeout(
        connect=TEI_CONNECT_TIMEOUT_SECONDS,
        read=TEI_READ_TIMEOUT_SECONDS,
        write=TEI_WRITE_TIMEOUT_SECONDS,
        pool=TEI_POOL_TIMEOUT_SECONDS,
    )


def _tei_limits() -> httpx.Limits:
    return httpx.Limits(
        max_connections=int(os.getenv('TEI_MAX_CONNECTIONS', '32')),
        max_keepalive_connections=int(
            os.getenv('TEI_MAX_KEEPALIVE_CONNECTIONS', '16')
        ),
    )


async def get_tei_client() -> httpx.AsyncClient:
    global _tei_client, _tei_client_loop

    loop = asyncio.get_running_loop()
    if (
        _tei_client is not None
        and not _tei_client.is_closed
        and _tei_client_loop is loop
    ):
        return _tei_client

    async with _tei_client_lock:
        if (
            _tei_client is not None
            and not _tei_client.is_closed
            and _tei_client_loop is loop
        ):
            return _tei_client
        if _tei_client is not None and not _tei_client.is_closed:
            if _tei_client_loop is loop:
                await _tei_client.aclose()
            else:
                logger.debug(
                    'Dropping TEI client created by a different event loop.'
                )
        _tei_client = httpx.AsyncClient(
            timeout=_tei_timeout(),
            limits=_tei_limits(),
            headers={'Content-Type': 'application/json'},
        )
        _tei_client_loop = loop
        return _tei_client


async def close_tei_client() -> None:
    global _tei_client, _tei_client_loop

    if _tei_client is not None and not _tei_client.is_closed:
        loop = asyncio.get_running_loop()
        if _tei_client_loop is loop:
            await _tei_client.aclose()
        else:
            logger.debug(
                'Dropping TEI client close requested from a different '
                'event loop.'
            )
    _tei_client = None
    _tei_client_loop = None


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

    response = None
    for attempt in range(1, TEI_MAX_RETRY_ATTEMPTS + 1):
        try:
            client = await get_tei_client()
            response = await client.post(
                f'{TEI_API}/embed',
                json={'inputs': processed_inputs},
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


__all__ = [
    'DEFAULT_EMBEDDING_MODEL',
    'TEI_API',
    'TEI_TOKEN_LIMIT',
    'close_tei_client',
    'count_tokens',
    'get_tei_client',
    'text_encode',
    'trim_tokens',
    'truncate_normalization',
]
