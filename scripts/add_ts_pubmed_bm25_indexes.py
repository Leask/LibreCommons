import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import lib.psql as psql


INDEX_STATEMENTS = [
    (
        'ts_pubmed_article_abstracts_bm25_idx',
        (
            'CREATE INDEX IF NOT EXISTS '
            'ts_pubmed_article_abstracts_bm25_idx '
            'ON pubmed.ts_pubmed_article_abstracts '
            'USING bm25 (article_id, abstract_text) '
            'WITH (key_field=article_id)'
        ),
    ),
    (
        'ts_pubmed_article_introductions_bm25_idx',
        (
            'CREATE INDEX IF NOT EXISTS '
            'ts_pubmed_article_introductions_bm25_idx '
            'ON pubmed.ts_pubmed_article_introductions '
            'USING bm25 (article_id, introduction_text) '
            'WITH (key_field=article_id)'
        ),
    ),
]


def _check_index(index_name: str) -> bool:
    sql = '''
        SELECT 1
        FROM pg_indexes
        WHERE schemaname = 'pubmed'
          AND indexname = %s
        LIMIT 1
    '''
    rows = psql.query(sql, (index_name,))
    return bool(rows)


def main() -> None:
    print('Adding BM25 indexes for PubMed ts tables...')
    try:
        for index_name, ddl in INDEX_STATEMENTS:
            try:
                print(f'Creating index: {index_name}')
                psql.execute(ddl)
                if _check_index(index_name):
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
        if psql.pool is not None:
            psql.pool.close()


if __name__ == '__main__':
    main()
