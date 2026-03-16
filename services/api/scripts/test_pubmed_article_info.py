#!/usr/bin/env python3
"""
Temporary helper script to fetch PubMed article metadata for manual inspection.
"""

import asyncio
import json
import sys

from pathlib import Path
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=PROJECT_ROOT / ".env")

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from lib._pubmed import get_pubmed_article_info_by_id  # noqa: E402
from lib import clean  # noqa: E402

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
