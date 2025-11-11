#!/usr/bin/env python3
"""Utility to print raw vs packed meta outputs for arXiv and PubMed."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from pprint import pprint


PROJECT_ROOT = Path(__file__).resolve().parent


def _load_env_file(env_path: Path) -> None:
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding='utf-8').splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#') or '=' not in stripped:
            continue
        key, value = stripped.split('=', 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


async def _run_demo() -> None:
    from handler import _arxiv, _pubmed
    from handler.unified import (
        get_arxiv_meta_by_paper_id_or_hash,
        get_pubmed_article_by_id,
    )

    arxiv_id = os.environ.get('ARXIV_SAMPLE_ID', '2404.12345')
    pubmed_id = os.environ.get('PUBMED_SAMPLE_PMCID', '10554290')

    print(f"=== arXiv lookup (paper or hash: {arxiv_id}) ===")
    arxiv_raw = await _arxiv.get_arxiv_meta_by_paper_id_or_hash(arxiv_id)
    arxiv_packed = await get_arxiv_meta_by_paper_id_or_hash(arxiv_id)
    if arxiv_raw is None or arxiv_packed is None:
        print('No arXiv record found.')
    else:
        print('-- raw --')
        pprint(_truncate_text_fields(arxiv_raw))
        print('-- packed --')
        pprint(_truncate_text_fields(arxiv_packed))

    print()
    print(f"=== PubMed lookup (identifier: {pubmed_id}) ===")
    pubmed_raw = await _pubmed.get_article_info_by_id(pubmed_id, id_type='pmcid')
    pubmed_packed = await get_pubmed_article_by_id(pubmed_id, id_type='pmcid')
    if pubmed_raw is None or pubmed_packed is None:
        print('No PubMed record found.')
    else:
        print('-- raw --')
        pprint(_truncate_text_fields(pubmed_raw))
        print('-- packed --')
        pprint(_truncate_text_fields(pubmed_packed))


def main() -> None:
    _load_env_file(PROJECT_ROOT / '.env')
    asyncio.run(_run_demo())


def _truncate_text_fields(obj, limit: int = 160):
    if isinstance(obj, dict):
        result = {}
        for key, value in obj.items():
            if key in {'abstract', 'introduction'} and isinstance(value, str):
                result[key] = _clip_text(value, limit)
            else:
                result[key] = _truncate_text_fields(value, limit)
        return result
    if isinstance(obj, list):
        return [_truncate_text_fields(item, limit) for item in obj]
    return obj


def _clip_text(text: str, limit: int) -> str:
    stripped = text.strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[:limit].rstrip() + '…'


if __name__ == '__main__':
    main()
