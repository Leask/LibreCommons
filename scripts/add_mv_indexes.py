import asyncio

from lib.db import execute

VIEWS = [
    'pubmed.mv_pubmed_article_abstracts',
    'pubmed.mv_pubmed_article_categories',
    'pubmed.mv_pubmed_article_introductions',
    'pubmed.mv_pubmed_article_pub_month',
    'pubmed.mv_pubmed_article_conclusion',
    'pubmed.mv_pubmed_article_pub_date',
    'pubmed.mv_pubmed_article_methods',
    'pubmed.mv_pubmed_article_results',
    'pubmed.mv_pubmed_article_discussion'
]

async def main():
    print("Adding UNIQUE INDEXes to Materialized Views...")
    for view in VIEWS:
        index_name = f"{view.split('.')[-1]}_uidx"
        try:
            print(f"Creating unique index {index_name} on {view}...")
            await execute(
                f'CREATE UNIQUE INDEX IF NOT EXISTS {index_name} '
                f'ON {view} (article_id)'
            )
            print(f"✅ Created index on {view}")
        except Exception as e:
            print(f"❌ Failed to create index on {view}: {e}")

if __name__ == "__main__":
    asyncio.run(main())
