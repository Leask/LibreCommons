import asyncio
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.db import execute

async def add_index():
    print("Adding missing index on pubmed.ts_pubmed_article_fs_map(pmcid)...")

    sql = """
    CREATE INDEX IF NOT EXISTS idx_ts_pubmed_article_fs_map_pmcid
    ON pubmed.ts_pubmed_article_fs_map (pmcid);
    """

    try:
        await execute(sql)
        print("✅ Index created successfully.")
    except Exception as e:
        print(f"❌ Failed to create index: {e}")

if __name__ == "__main__":
    asyncio.run(add_index())
