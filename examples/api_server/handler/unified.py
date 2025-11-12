from __future__ import annotations

import os

from typing import Literal

from ._arxiv import (
    _format_arxiv_pub_date,
    get_paper_info_by_id,
    get_knowledge_cutoff_date as _get_arxiv_knowledge_cutoff,
)
from ._pubmed import (
    _format_pubmed_pub_date,
    get_article_info_by_id,
    get_pubmed_knowledge_cutoff_date as _get_pubmed_knowledge_cutoff,
)

__all__ = [
    'get_arxiv_meta_by_paper_id_or_hash',
    'get_pubmed_article_by_id',
    'get_meta_by_unified_id',
    'get_knowledge_cutoff_date',
]


def _public_base_url() -> str:
    base = os.getenv('NEXT_PUBLIC_BASE_URL') or 'http://127.0.0.1:8080'
    return base.rstrip('/')


def _parse_arxiv_identifier(identifier: str) -> tuple[str, Literal['hash', 'paper_id']]:
    if not identifier:
        raise ValueError('Identifier must be non-empty')
    parts = identifier.split(':', 2)
    if len(parts) != 3 or parts[0].lower() != 'arxiv':
        raise ValueError(f'Invalid arXiv identifier: {identifier}')
    _, id_type, value = parts
    id_type = id_type.lower()
    types = ['hash', 'id', 'paper_id']
    if id_type not in types:
        raise ValueError(f'Invalid arXiv identifier type: {id_type}')
    return value, id_type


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
            'paper_id': paper_id,
            'submitter': meta.get('submitter') or [],
            'report_no': meta.get('report_no') or '',
            'versions': meta.get('versions') or [],
            'url_pdf': meta.get('url') or '',
            'comments': meta.get('comments') or '',
        },
    }


async def get_arxiv_meta_by_paper_id_or_hash(paper_id_or_hash: str):
    value, id_type = _parse_arxiv_identifier(paper_id_or_hash)
    raw = await get_paper_info_by_id(value, id_type=id_type)
    return pack_arxiv_meta(raw) if raw else None


def _parse_pubmed_identifier(identifier: str) -> tuple[str, Literal['pmid', 'pmcid', 'uuid', 'article_id']]:
    if not identifier:
        raise ValueError('Identifier must be non-empty')
    parts = identifier.split(':', 2)
    if len(parts) != 3 or parts[0] != 'pubmed':
        raise ValueError(f'Invalid PubMed identifier: {identifier}')
    _, id_type, value = parts
    id_type = id_type.lower()
    types = ['article_id', 'pmid', 'pmcid', 'uuid']
    if id_type not in types:
        raise ValueError(f'Unsupported PubMed id type: {id_type}')
    return value, id_type


def pack_pubmed_meta(meta: dict) -> dict:
    hash_value = meta.get('hash') or ''
    url_source = meta.get('url') or ''
    url_ii = f"https://commons.ii.inc/article/{hash_value}" if hash_value else ''
    base_url = _public_base_url()
    url_markdown = f"{base_url}/api/pubmed/markdown/{hash_value}" if hash_value else ''

    return {
        'id': f'pubmed:uuid:{hash_value}' if hash_value else '',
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
            'pmid': meta.get('pmid') or '',
            'pmcid': meta.get('pmcid') or '',
        },
    }


async def get_pubmed_article_by_id(
    identifier: str,
    id_type: Literal['article_id', 'pmid', 'pmcid', 'doi', 'uuid'] = 'pmid',
):
    if identifier.lower().startswith('pubmed:'):
        identifier, id_type = _parse_pubmed_identifier(identifier)
    raw = await get_article_info_by_id(identifier, id_type)
    return pack_pubmed_meta(raw) if raw else None


async def get_meta_by_unified_id(identifier: str) -> dict:
    normalized = (identifier or '').strip()
    if not normalized:
        raise ValueError('Identifier must begin with arxiv: or pubmed:')
    lowered = normalized.lower()
    if lowered.startswith('arxiv:'):
        record = await get_arxiv_meta_by_paper_id_or_hash(normalized)
    elif lowered.startswith('pubmed:'):
        record = await get_pubmed_article_by_id(normalized)
    else:
        raise ValueError('Identifier must begin with arxiv: or pubmed:')
    if record is None:
        raise LookupError('Record not found')
    return record


def get_knowledge_cutoff_date() -> dict[str, str | None]:
    """Return the latest cutoff dates for both arXiv and PubMed sources."""
    return {
        'arxiv_cutoff_date': _get_arxiv_knowledge_cutoff(),
        'pubmed_cutoff_date': _get_pubmed_knowledge_cutoff(),
    }
