import base64
import logging
import os
from typing import List, Union

import httpx

from lib.ordered_executor import OrderedAsyncExecutor
from lib.upstream import UpstreamGateSpec, run_upstream_operation
from lib.utilitas import read_file_bytes, split_pdf, to_data_url


logger = logging.getLogger(__name__)
_PDF_PREPROCESS_EXECUTOR = OrderedAsyncExecutor('ocr-pdf-preprocess')


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)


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


async def get_pdf_data_urls_async(
    file_input: Union[str, bytes],
    max_pages: int = 30,
    max_bytes: int = 5 * 1024 * 1024,
) -> List[str]:
    """Prepare OCR PDF chunks without blocking the caller's event loop.

    PDF rewriting is CPU-heavy and can take minutes for pathological files.
    A dedicated one-worker executor keeps requests ordered while allowing the
    API or Hamster event loop to continue serving unrelated work.
    """
    return await _PDF_PREPROCESS_EXECUTOR.run(
        get_pdf_data_urls,
        file_input,
        max_pages=max_pages,
        max_bytes=max_bytes,
    )


def decode_ocr_image(image_base64: str) -> tuple[bytes, str]:
    if ',' in image_base64:
        header, encoded = image_base64.split(',', 1)
    else:
        header, encoded = '', image_base64

    content_type = 'image/png'
    if header.startswith('data:'):
        content_type = header[5:].split(';', 1)[0] or content_type
    return base64.b64decode(encoded), content_type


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
    data_urls = await get_pdf_data_urls_async(file_input)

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
    except Exception as exc:
        print(f'OCR failed: {type(exc).__name__}: {exc}')
        raise

    if text_only:
        markdowns = []
        for result in results:
            for page in result.get('pages', []):
                markdowns.append(page.get('markdown', ''))
        return '\n\n'.join(markdowns)

    if not results:
        raise ValueError('OCR failed: No results')
    merged_resp = results[0]
    for result in results[1:]:
        merged_resp.setdefault('pages', []).extend(result.get('pages', []))
    return merged_resp


__all__ = [
    'decode_ocr_image',
    'get_pdf_data_urls',
    'get_pdf_data_urls_async',
    'ocr',
]
