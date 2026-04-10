import asyncio
from pprint import pprint
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.db import query

async def check_indexes():
    table_name = 'ts_pubmed_article_fs_map'
    schema_name = 'pubmed'

    print(f"Checking indexes for {schema_name}.{table_name}...")

    sql = """
    SELECT indexname, indexdef
    FROM pg_indexes
    WHERE schemaname = 'pubmed' AND tablename = 'ts_pubmed_article_fs_map';
    """

    rows = await query(sql)
    if not rows:
        print("No indexes found!")
    else:
        for row in rows:
            print(f"- {row['indexname']}: {row['indexdef']}")

    print("\nChecking foreign key constraints...")
    sql_fk = """
    SELECT
        tc.table_schema,
        tc.constraint_name,
        tc.table_name,
        kcu.column_name,
        ccu.table_schema AS foreign_table_schema,
        ccu.table_name AS foreign_table_name,
        ccu.column_name AS foreign_column_name
    FROM
        information_schema.table_constraints AS tc
        JOIN information_schema.key_column_usage AS kcu
          ON tc.constraint_name = kcu.constraint_name
          AND tc.table_schema = kcu.table_schema
        JOIN information_schema.constraint_column_usage AS ccu
          ON ccu.constraint_name = tc.constraint_name
          AND ccu.table_schema = tc.table_schema
    WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_name='ts_pubmed_article_fs_map' AND tc.table_schema='pubmed';
    """

    fks = await query(sql_fk)
    if not fks:
         print("No FKs found via information_schema check (might be incomplete if query is simple).")
    else:
        for fk in fks:
            pprint(fk)

if __name__ == "__main__":
    asyncio.run(check_indexes())
