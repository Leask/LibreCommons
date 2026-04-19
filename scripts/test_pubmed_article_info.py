#!/usr/bin/env python3
"""
Temporary helper script to fetch PubMed article metadata for manual inspection.
"""

import asyncio
import json
import sys

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.env import load_root_env  # noqa: E402

load_root_env()

from lib.pubmed import get_pubmed_article_info_by_id  # noqa: E402
from api.lifecycle import clean  # noqa: E402

async def main() -> None:
    pmcid = '10554290'
    info = await get_pubmed_article_info_by_id(f'pubmed:PMC{pmcid}')
    if info is None:
        print(f'No article found for pmcid={pmcid}')
        return
    print(json.dumps(info, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        asyncio.run(clean())
