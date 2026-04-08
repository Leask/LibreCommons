#!/usr/bin/env python3
"""
Temporary helper script to fetch PubMed article metadata for manual inspection.
"""

import asyncio
import json
import sys

from pathlib import Path

API_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = API_ROOT.parent

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.env import load_root_env  # noqa: E402

load_root_env()

from lib.retrieval.pubmed import get_pubmed_article_info_by_id  # noqa: E402
from api.lib import clean  # noqa: E402

async def main() -> None:
    article_id = 6142212
    info = await get_pubmed_article_info_by_id(article_id)
    if info is None:
        print(f"No article found for article_id={article_id}")
        return
    print(json.dumps(info, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        asyncio.run(clean())
