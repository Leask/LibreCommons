
import sys
import os
import logging

# Ensure imports work
sys.path.append(os.getcwd())
sys.path.append(os.path.join(os.getcwd(), 'services/api'))

from lib.psql import execute

def add_index():
    print("Adding missing index on pubmed.ts_pubmed_article_fs_map(pmcid)...")

    sql = """
    CREATE INDEX IF NOT EXISTS idx_ts_pubmed_article_fs_map_pmcid
    ON pubmed.ts_pubmed_article_fs_map (pmcid);
    """

    try:
        execute(sql)
        print("✅ Index created successfully.")
    except Exception as e:
        print(f"❌ Failed to create index: {e}")

if __name__ == "__main__":
    add_index()
