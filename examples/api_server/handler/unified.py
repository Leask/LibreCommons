from __future__ import annotations

import os

from typing import Literal, Optional, Union

from ._arxiv import (
    get_paper_info_by_id,
    get_knowledge_cutoff_date as _get_arxiv_knowledge_cutoff,
    get_arxiv_markdown_content,
)
from ._pubmed import (
    get_article_info_by_id,
    get_pubmed_knowledge_cutoff_date as _get_pubmed_knowledge_cutoff,
    get_pubmed_markdown_content,
)

from .shared import (
    MAX_DISTANCE, MAX_SCORE, MAX_AUTHORS_AND_ORGS, parse_request, unaccent,
    url_exists, download
)

__all__ = [
    'get_meta_by_id',
    'get_knowledge_cutoff_date',
    'get_markdown_by_id',
]


def _format_arxiv_pub_date(pub_date_year_month: Optional[int]) -> str:
    if not pub_date_year_month:
        return "0000-00-00"
    try:
        digits = f"{int(pub_date_year_month):06d}"
        year = digits[:4]
        month = digits[4:6]
        return f"{year}-{month}-00"
    except Exception:
        return "0000-00-00"


def _format_pubmed_pub_date(meta: dict) -> str:
    first_day = meta.get('pub_date_first_day')
    if first_day:
        return first_day
    pub_date_year_month = meta.get('pub_date_year_month')
    if pub_date_year_month:
        digits = f"{int(pub_date_year_month):06d}"
        return f"{digits[:4]}-{digits[4:6]}-00"
    pub_date_year = meta.get('pub_date_year')
    if pub_date_year:
        return f"{int(pub_date_year):04d}-00-00"
    return None


def _public_base_url() -> str:
    base = os.getenv('NEXT_PUBLIC_BASE_URL') or 'http://127.0.0.1:8080'
    return base.rstrip('/')


IdentifierSource = Literal['arxiv', 'pubmed']
IdentifierType = Literal[
    'id',
    'hash',
    'paper_id',
    'uuid',
    'pmid',
    'pmcid',
    'doi',
]


def _parse_identifier(identifier: str) -> tuple[IdentifierSource, IdentifierType, str]:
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
        valid_types = ['id', 'pmid', 'pmcid', 'uuid', 'doi']
    else:
        raise ValueError(f'Unsupported identifier source: {source}')
    if id_type not in valid_types:
        raise ValueError(
            f'Unsupported identifier type {id_type!r} for source {source!r}'
        )
    return source, id_type, value


def pack_arxiv_meta(meta: dict) -> dict:
    hash_value = meta.get('hash') or ''
    paper_id = meta.get('paper_id') or ''
    url_source = f"https://arxiv.org/abs/{paper_id}" if paper_id else ''
    url_ii = f"https://commons.ii.inc/paper/{paper_id}" if paper_id else ''
    base_url = _public_base_url()
    url_markdown = f"{base_url}/api/arxiv/markdown/{hash_value}" if hash_value else ''
    return {
        'id': f'arxiv:hash:{hash_value}' if hash_value else '',
        'doi': meta.get('doi') or '',
        'title': meta.get('title') or '',
        'abstract': meta.get('abstract') or '',
        'introduction': meta.get('introduction') or '',
        'authors': meta.get('authors') or [],
        'organizations': meta.get('organizations') or [],
        'categories': meta.get('categories') or [],
        'pub_date': _format_arxiv_pub_date(meta.get('pub_date_year_month')),
        'journal': meta.get('journal_ref') or '',
        'license': meta.get('license') or '',
        'reference_count': meta.get('citation_count') or 0,
        'url_ii': url_ii,
        'url_source': url_source,
        'url_markdown': url_markdown,
        'extended': {
            '_id': meta.get('id') or 0,
            'hash': hash_value,
            'paper_id': paper_id,
            'submitter': meta.get('submitter') or [],
            'report_no': meta.get('report_no') or '',
            'versions': meta.get('versions') or [],
            'url_pdf': meta.get('url') or '',
            'comments': meta.get('comments') or '',
        },
    }


def pack_pubmed_meta(meta: dict) -> dict:
    hash_value = meta.get('hash') or ''
    url_source = meta.get('url') or ''
    url_ii = f"https://commons.ii.inc/article/{hash_value}" if hash_value else ''
    base_url = _public_base_url()
    url_markdown = f"{base_url}/api/pubmed/markdown/{hash_value}" if hash_value else ''
    return {
        'id': f'pubmed:hash:{hash_value}' if hash_value else '',
        'doi': meta.get('doi') or '',
        'title': meta.get('title') or '',
        'abstract': meta.get('abstract') or '',
        'introduction': meta.get('introduction') or '',
        'authors': meta.get('authors') or [],
        'organizations': [],
        'categories': meta.get('categories') or [],
        'pub_date': _format_pubmed_pub_date(meta),
        'journal': meta.get('journal') or '',
        'license': '',
        'reference_count': meta.get('citation_count') or 0,
        'url_ii': url_ii,
        'url_source': url_source,
        'url_markdown': url_markdown,
        'extended': {
            '_id': str(meta.get('id') or ''),
            'hash': hash_value,
            'pmid': meta.get('pmid') or '',
            'pmcid': meta.get('pmcid') or '',
        },
    }


async def get_meta_by_id(identifier: str) -> dict:
    source, id_type, value = _parse_identifier(identifier)
    if source == 'arxiv':
        raw = await get_paper_info_by_id(value, id_type=id_type)
        record = pack_arxiv_meta(raw) if raw else None
    elif source == 'pubmed':
        raw = await get_article_info_by_id(value, id_type)
        record = pack_pubmed_meta(raw) if raw else None
    else:
        # This case should ideally be caught by _parse_identifier, but as a safeguard
        raise ValueError(f'Unsupported identifier source: {source}')
    if record is None:
        raise LookupError('Record not found')
    return record


def get_knowledge_cutoff_date() -> dict[str, str | None]:
    """Return the latest cutoff dates for both arXiv and PubMed sources."""
    return {
        'arxiv_cutoff_date': _get_arxiv_knowledge_cutoff(),
        'pubmed_cutoff_date': _get_pubmed_knowledge_cutoff(),
    }


async def get_markdown_by_id(
    identifier: str, force_fetch: bool = False
) -> tuple[Optional[str], Optional[str]]:
    source, _, value = _parse_identifier(identifier)
    if source == 'arxiv':
        return await get_arxiv_markdown_content(value, force_fetch=force_fetch)
    elif source == 'pubmed':
        return await get_pubmed_markdown_content(value)
    return None, None
