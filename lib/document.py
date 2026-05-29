from __future__ import annotations

import hashlib
import mimetypes
import os
import re
from dataclasses import dataclass
from typing import Dict, Optional
from urllib.parse import quote, urlsplit

import httpx
import nltk

from lib.s3 import (
    async_download_s3_text,
    async_put_s3_bytes,
    async_s3_key_exists,
    build_public_s3_url,
    build_s3_uri,
)
from lib.ocr import decode_ocr_image


nltkReady = False
DOCUMENT_CACHE_BUCKET_ENV = 'COMMONS_DOCUMENT_CACHE_BUCKET'
DOCUMENT_CACHE_ENDPOINT_ENV = 'COMMONS_DOCUMENT_CACHE_ENDPOINT'
DOCUMENT_CACHE_PUBLIC_BASE_URL_ENV = 'COMMONS_DOCUMENT_CACHE_PUBLIC_BASE_URL'
DOCUMENT_CACHE_PREFIX_ENV = 'COMMONS_DOCUMENT_CACHE_PREFIX'


def init():
    global nltkReady
    if not nltkReady:
        nltk.download('punkt_tab')
        nltkReady = True


def chunk_by_sentence(document):
    init()
    return nltk.sent_tokenize(document)


def chunk(document, size=1024, overlap=1, join=True):
    chunks, maxLen = [], int(size / 3)
    sentences = chunk_by_sentence(document)
    for i in range(len(sentences)):
        subs = []
        if len(sentences[i]) > maxLen:
            for word in re.split(r'\s+', sentences[i]):
                if len(subs) and len(subs[-1]) + 1 + len(word) < maxLen:
                    subs[-1] += f' {word}'
                else:
                    subs.append(word)
        else:
            subs.append(sentences[i])
        for j in range(len(subs)):
            if len(chunks) and len(' '.join(chunks[-1])) + len(subs[j]) < size:
                chunks[-1].append(subs[j])
            else:
                chunks.append(
                    (chunks[-1][-overlap:] if len(chunks) else []) + [subs[j]]
                )
    return [' '.join(chunk) for chunk in chunks] if join else chunks


@dataclass
class SectionContent:
    abstract: Optional[str] = None
    introduction: Optional[str] = None
    methods: Optional[str] = None
    results: Optional[str] = None
    discussion: Optional[str] = None
    conclusion: Optional[str] = None


class HeadingExtractor:
    def __init__(self):
        self.abstract_pattern = re.compile(
            r'^#+\s*Abstract\s*$',
            re.IGNORECASE | re.MULTILINE,
        )
        self.intro_pattern = re.compile(
            r'^#+\s*(?:1\.?|I\.?)?\s*Introduction\s*$',
            re.IGNORECASE | re.MULTILINE,
        )
        self.methods_pattern = re.compile(
            (
                r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*'
                r'(?:Methods?|Methodology|Materials?\s*(?:and|&)'
                r'\s*Methods?|Experimental)\s*$'
            ),
            re.IGNORECASE | re.MULTILINE,
        )
        self.results_pattern = re.compile(
            r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*(?:Results?|Findings)\s*$',
            re.IGNORECASE | re.MULTILINE,
        )
        self.discussion_pattern = re.compile(
            (
                r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*'
                r'(?:Discussion|Results?\s*(?:and|&)\s*Discussion)\s*$'
            ),
            re.IGNORECASE | re.MULTILINE,
        )
        self.conclusion_pattern = re.compile(
            (
                r'^#+\s*(?:\d+\.?|[IVX]+\.?)?\s*'
                r'(?:Conclusion|Conclusions|Discussion\s*(?:and|&)'
                r'\s*Conclusion|Summary|Concluding\s*Remarks)\s*$'
            ),
            re.IGNORECASE | re.MULTILINE,
        )
        self.header_pattern = re.compile(r'^#+\s+.*$', re.MULTILINE)

    def extract_sections(self, markdown_text: str) -> SectionContent:
        if not markdown_text:
            return SectionContent()

        intro_text = self._extract_specific_section(
            markdown_text, self.intro_pattern
        )
        methods_text = self._extract_specific_section(
            markdown_text, self.methods_pattern
        )
        results_text = self._extract_specific_section(
            markdown_text, self.results_pattern
        )
        discussion_text = self._extract_specific_section(
            markdown_text, self.discussion_pattern
        )
        conclusion_text = self._extract_specific_section(
            markdown_text, self.conclusion_pattern
        )
        abstract_text = self._extract_specific_section(
            markdown_text, self.abstract_pattern
        )

        return SectionContent(
            abstract=abstract_text,
            introduction=intro_text,
            methods=methods_text,
            results=results_text,
            discussion=discussion_text,
            conclusion=conclusion_text,
        )

    def _extract_specific_section(
        self,
        text: str,
        pattern: re.Pattern,
    ) -> Optional[str]:
        match = pattern.search(text)
        if not match:
            return None

        start_index = match.end()
        next_header_match = self.header_pattern.search(text, pos=start_index)

        if next_header_match:
            end_index = next_header_match.start()
            section_content = text[start_index:end_index]
        else:
            section_content = text[start_index:]

        return section_content.strip()


def extract_key_sections(markdown_text: str) -> Dict[str, Optional[str]]:
    extractor = HeadingExtractor()
    sections = extractor.extract_sections(markdown_text)

    return {
        'abstract': sections.abstract,
        'introduction': sections.introduction,
        'methods': sections.methods,
        'results': sections.results,
        'discussion': sections.discussion,
        'conclusion': sections.conclusion,
    }


@dataclass(frozen=True)
class CachedDocument:
    standard_id: str
    bucket: str
    key: str
    url: str


def get_document_cache_bucket() -> str:
    bucket = os.getenv(DOCUMENT_CACHE_BUCKET_ENV, '').strip()
    if bucket:
        return bucket
    raise RuntimeError(
        'Document cache bucket is not configured. '
        f'Set {DOCUMENT_CACHE_BUCKET_ENV}.'
    )


def normalize_standard_document_id(source: str, article_id: str) -> str:
    normalized_source = source.strip().lower()
    normalized_article_id = str(article_id).strip()
    if normalized_source not in {'arxiv', 'pubmed', 'policy', 'github'}:
        raise ValueError(f'Unsupported document cache source: {source}')
    if not normalized_article_id:
        raise ValueError('Document cache article id must be non-empty.')
    if normalized_source == 'pubmed':
        upper_article_id = normalized_article_id.upper()
        if upper_article_id.startswith('PMCID:'):
            normalized_article_id = normalized_article_id.split(':', 1)[1]
            upper_article_id = normalized_article_id.upper()
        elif upper_article_id.startswith('PMID:'):
            pmid = normalized_article_id.split(':', 1)[1]
            return f'PMID:{pmid}'
        if upper_article_id.startswith('PMC'):
            pmcid = normalized_article_id
            if not pmcid.startswith('PMC'):
                pmcid = f'PMC{pmcid[3:]}'
            return f'PMCID:{pmcid}'
        if upper_article_id.startswith('PM'):
            pmid = normalized_article_id[2:]
            return f'PMID:{pmid}'
        if normalized_article_id.isdigit():
            return f'PMCID:PMC{normalized_article_id}'
    return f'{normalized_source}:{normalized_article_id}'


def split_standard_document_id(standard_id: str) -> tuple[str, str]:
    source, separator, article_id = standard_id.partition(':')
    if not separator:
        raise ValueError(f'Invalid standard document id: {standard_id}')
    return source, article_id


def _safe_path_segment(value: str) -> str:
    return quote(value.strip(), safe='._-')


def _safe_article_id_path(value: str) -> str:
    parts = []
    for part in value.strip().split('/'):
        if part in {'', '.', '..'}:
            raise ValueError(f'Invalid document cache article id: {value}')
        parts.append(_safe_path_segment(part))
    return '/'.join(parts)


def document_cache_prefix(standard_id: str) -> str:
    source, article_id = split_standard_document_id(standard_id)
    digest = hashlib.sha256(standard_id.encode('utf-8')).hexdigest()
    base_prefix = os.getenv(DOCUMENT_CACHE_PREFIX_ENV, '').strip('/')
    parts = [
        source.lower(),
        digest[:2],
        digest[2:4],
        digest[4:6],
        _safe_article_id_path(article_id),
    ]
    prefix = '/'.join(parts)
    return f'{base_prefix}/{prefix}' if base_prefix else prefix


def document_markdown_key(standard_id: str) -> str:
    return f'{document_cache_prefix(standard_id)}/index.md'


def document_preview_key(standard_id: str) -> str:
    return f'{document_cache_prefix(standard_id)}/index.png'


def document_asset_key(standard_id: str, filename: str) -> str:
    safe_name = _safe_path_segment(filename)
    return f'{document_cache_prefix(standard_id)}/assets/{safe_name}'


def s3_uri_for_key(key: str, bucket: Optional[str] = None) -> str:
    return build_s3_uri(bucket or get_document_cache_bucket(), key)


def _document_cache_endpoint_url() -> Optional[str]:
    value = (
        os.getenv(DOCUMENT_CACHE_ENDPOINT_ENV)
        or os.getenv('AWS_ENDPOINT_URL_S3')
        or ''
    )
    value = value.strip()
    return value or None


def _document_cache_public_endpoint_url() -> Optional[str]:
    value = (
        os.getenv('S3_PUBLIC_ENDPOINT')
        or os.getenv(DOCUMENT_CACHE_ENDPOINT_ENV)
        or os.getenv('AWS_ENDPOINT_URL_S3')
        or ''
    )
    value = value.strip()
    return value or None


def public_url_for_key(key: str, bucket: Optional[str] = None) -> str:
    bucket_name = bucket or get_document_cache_bucket()
    base_url = os.getenv(DOCUMENT_CACHE_PUBLIC_BASE_URL_ENV, '').strip() or None
    return build_public_s3_url(
        bucket_name,
        key,
        public_base_url=base_url,
        endpoint_url=_document_cache_public_endpoint_url(),
    )


def _has_public_document_cache_base_url() -> bool:
    return bool(os.getenv(DOCUMENT_CACHE_PUBLIC_BASE_URL_ENV, '').strip())


async def _public_cached_key_exists(url: str) -> Optional[bool]:
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=10.0,
        ) as client:
            response = await client.head(url)
    except httpx.TransportError:
        return None
    # S3-compatible public gateways can return 403 instead of 404 for
    # missing objects when directory listing is denied.
    if response.status_code in {403, 404}:
        return False
    if response.status_code >= 500:
        return None
    response.raise_for_status()
    return True


async def _download_public_cached_text(url: str) -> Optional[str]:
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=30.0,
        ) as client:
            response = await client.get(url)
    except httpx.TransportError:
        return None
    if response.status_code in {403, 404}:
        return None
    if response.status_code >= 500:
        return None
    response.raise_for_status()
    return response.text


async def download_cached_markdown(standard_id: str) -> Optional[str]:
    bucket = get_document_cache_bucket()
    key = document_markdown_key(standard_id)
    if _has_public_document_cache_base_url():
        markdown = await _download_public_cached_text(
            public_url_for_key(key, bucket=bucket),
        )
        if markdown is not None:
            return markdown
    return await async_download_s3_text(
        bucket,
        key,
        endpoint_url=_document_cache_endpoint_url(),
    )


async def cached_markdown(standard_id: str) -> Optional[CachedDocument]:
    bucket = get_document_cache_bucket()
    key = document_markdown_key(standard_id)
    public_url = public_url_for_key(key, bucket=bucket)
    if _has_public_document_cache_base_url():
        exists = await _public_cached_key_exists(public_url)
        if exists is None:
            exists = await async_s3_key_exists(
                bucket,
                key,
                endpoint_url=_document_cache_endpoint_url(),
            )
    else:
        exists = await async_s3_key_exists(
            bucket,
            key,
            endpoint_url=_document_cache_endpoint_url(),
        )
    if exists:
        return CachedDocument(
            standard_id=standard_id,
            bucket=bucket,
            key=key,
            url=public_url,
        )
    return None


async def upload_bytes(
    key: str,
    data: bytes,
    content_type: str,
    *,
    bucket: Optional[str] = None,
) -> str:
    bucket_name = bucket or get_document_cache_bucket()
    await async_put_s3_bytes(
        bucket_name,
        key,
        data,
        content_type,
        create_bucket_on_missing=True,
        endpoint_url=_document_cache_endpoint_url(),
    )
    return public_url_for_key(key, bucket=bucket_name)


async def upload_markdown(standard_id: str, markdown: str) -> CachedDocument:
    bucket = get_document_cache_bucket()
    key = document_markdown_key(standard_id)
    await upload_bytes(
        key,
        markdown.encode('utf-8'),
        'text/markdown; charset=utf-8',
        bucket=bucket,
    )
    return CachedDocument(
        standard_id=standard_id,
        bucket=bucket,
        key=key,
        url=public_url_for_key(key, bucket=bucket),
    )


def _asset_extension(content_type: str, name: str) -> str:
    mime = content_type.split(';', 1)[0].strip().lower()
    ext = mimetypes.guess_extension(mime) if mime else None
    if ext:
        ext = ext.lstrip('.')
    else:
        ext = os.path.splitext(urlsplit(name).path)[1].lstrip('.') or 'bin'
    if ext in {'jpe', 'jpeg'}:
        return 'jpg'
    if ext == 'svg+xml':
        return 'svg'
    return re.sub(r'[^A-Za-z0-9]+', '', ext).lower() or 'bin'


def asset_filename(name: str, content_type: str, data: bytes) -> str:
    ext = _asset_extension(content_type, name)
    digest = hashlib.sha256(data).hexdigest()[:20]
    return f'{digest}.{ext}'


async def upload_asset(
    standard_id: str,
    name: str,
    data: bytes,
    content_type: str,
) -> str:
    filename = asset_filename(name, content_type, data)
    key = document_asset_key(standard_id, filename)
    return await upload_bytes(key, data, content_type)


async def pack_ocr_markdown(
    standard_id: str,
    ocr_data: dict,
) -> tuple[str, CachedDocument]:
    markdown_pages: list[str] = []
    for page in ocr_data.get('pages', []):
        page_markdown = page.get('markdown', '')
        for image in page.get('images', []):
            image_id = image.get('id')
            image_base64 = image.get('image_base64')
            if not image_id or not image_base64:
                continue
            image_data, content_type = decode_ocr_image(image_base64)
            image_url = await upload_asset(
                standard_id,
                str(image_id),
                image_data,
                content_type,
            )
            page_markdown = page_markdown.replace(str(image_id), image_url)
        markdown_pages.append(page_markdown)

    markdown = '\n\n'.join(markdown_pages)
    cached = await upload_markdown(standard_id, markdown)
    return markdown, cached


__all__ = [
    'CachedDocument',
    'chunk',
    'chunk_by_sentence',
    'document_asset_key',
    'document_cache_prefix',
    'document_markdown_key',
    'document_preview_key',
    'download_cached_markdown',
    'get_document_cache_bucket',
    'extract_key_sections',
    'HeadingExtractor',
    'normalize_standard_document_id',
    'pack_ocr_markdown',
    'public_url_for_key',
    'SectionContent',
    's3_uri_for_key',
    'split_standard_document_id',
    'upload_asset',
    'upload_markdown',
]
