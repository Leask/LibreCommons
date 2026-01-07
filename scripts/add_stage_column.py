
import sys
import os
import logging

# Ensure imports work
sys.path.append(os.getcwd())
sys.path.append(os.path.join(os.getcwd(), 'services/api'))

from lib.psql import execute

def migrate_stage():
    print("Migrating: Adding 'stage' column and indexes...")

    # 1. Arxiv
    print("- Updating ts_arxiv...")
    try:
        execute("ALTER TABLE ts_arxiv ADD COLUMN IF NOT EXISTS stage INT DEFAULT 0")
        execute("CREATE INDEX IF NOT EXISTS idx_ts_arxiv_stage ON ts_arxiv (stage)")
        print("  ✅ ts_arxiv updated.")
    except Exception as e:
        print(f"  ❌ Failed ts_arxiv: {e}")

    # 2. MedPub
    print("- Updating pubmed.ts_pubmed_articles...")
    try:
        execute("ALTER TABLE pubmed.ts_pubmed_articles ADD COLUMN IF NOT EXISTS stage INT DEFAULT 0")
        execute("CREATE INDEX IF NOT EXISTS idx_ts_pubmed_articles_stage ON pubmed.ts_pubmed_articles (stage)")
        print("  ✅ pubmed.ts_pubmed_articles updated.")
    except Exception as e:
        print(f"  ❌ Failed pubmed.ts_pubmed_articles: {e}")

    print("Migration complete.")

if __name__ == "__main__":
    migrate_stage()
