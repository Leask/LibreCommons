
import asyncio
import sys
import os
import logging

# Ensure imports work
sys.path.append(os.getcwd())
sys.path.append(os.path.join(os.getcwd(), 'api'))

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
