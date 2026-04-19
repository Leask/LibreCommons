import asyncio
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import lib.db as db
from lib.schema import SCHEMA, index_name, table_name


PUBMED_TABLE = table_name('data_pubmed')

INDEX_STATEMENTS = [
    (
        'data_pubmed__title__bm25_idx',
        [
            'DROP INDEX CONCURRENTLY IF EXISTS '
            f"{index_name('data_pubmed__title__bm25_idx')}",
            (
                'CREATE INDEX CONCURRENTLY data_pubmed__title__bm25_idx '
                f'ON {PUBMED_TABLE} '
                'USING psql_bm25s (title) '
                "WITH (consistency = 'eventual', "
                'text_lowercase = true, '
                'text_stem_english = false, '
                'text_fold_diacritics = true) '
                "WHERE btrim(COALESCE(title, '')) <> ''"
            ),
        ],
    ),
    (
        'data_pubmed__abstract__bm25_idx',
        [
            'DROP INDEX CONCURRENTLY IF EXISTS '
            f"{index_name('data_pubmed__abstract__bm25_idx')}",
            (
                'CREATE INDEX CONCURRENTLY data_pubmed__abstract__bm25_idx '
                f'ON {PUBMED_TABLE} '
                'USING psql_bm25s (abstract) '
                "WITH (consistency = 'eventual', "
                'text_lowercase = true, '
                'text_stem_english = false, '
                'text_fold_diacritics = true) '
                "WHERE btrim(COALESCE(abstract, '')) <> ''"
            ),
        ],
    ),
    (
        'data_pubmed__introduction__bm25_idx',
        [
            'DROP INDEX CONCURRENTLY IF EXISTS '
            f"{index_name('data_pubmed__introduction__bm25_idx')}",
            (
                'CREATE INDEX CONCURRENTLY data_pubmed__introduction__bm25_idx '
                f'ON {PUBMED_TABLE} '
                'USING psql_bm25s (introduction) '
                "WITH (consistency = 'eventual', "
                'text_lowercase = true, '
                'text_stem_english = false, '
                'text_fold_diacritics = true) '
                "WHERE btrim(COALESCE(introduction, '')) <> ''"
            ),
        ],
    ),
]


async def _check_index(index_name: str) -> bool:
    sql = '''
        SELECT 1
        FROM pg_indexes
        WHERE schemaname = %s
          AND indexname = %s
        LIMIT 1
    '''
    rows = await db.query(sql, (SCHEMA, index_name))
    return bool(rows)


async def main() -> None:
    print('Rebuilding psql_bm25s indexes for PubMed ts tables...')
    try:
        await db.execute('CREATE EXTENSION IF NOT EXISTS psql_bm25s')
        for index_name, statements in INDEX_STATEMENTS:
            try:
                for statement in statements:
                    print(f'Executing for {index_name}: {statement}')
                    await db.execute(statement)
                if await _check_index(index_name):
                    print(f'✅ Ready: {index_name}')
                else:
                    raise RuntimeError(
                        f'Index {index_name} was not found after creation.'
                    )
            except Exception as exc:
                print(f'❌ Failed: {index_name} -> {exc}')
                raise
        print('Done.')
    finally:
        await db.clean_db()


if __name__ == '__main__':
    asyncio.run(main())
