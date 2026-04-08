import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import lib.psql as psql


INDEX_STATEMENTS = [
    (
        'ts_pubmed_articles_title_bm25_idx',
        [
            'DROP INDEX IF EXISTS pubmed.ts_pubmed_articles_title_bm25_idx',
            (
                'CREATE INDEX ts_pubmed_articles_title_bm25_idx '
                'ON pubmed.ts_pubmed_articles '
                'USING psql_bm25s '
                '((psql_bm25s_tokenize_text('
                "COALESCE(title, ''), true, NULL, false, true"
                "))) WHERE btrim(COALESCE(title, '')) <> ''"
            ),
        ],
    ),
    (
        'ts_pubmed_article_abstracts_bm25_idx',
        [
            'DROP INDEX IF EXISTS pubmed.ts_pubmed_article_abstracts_bm25_idx',
            (
                'CREATE INDEX ts_pubmed_article_abstracts_bm25_idx '
                'ON pubmed.ts_pubmed_article_abstracts '
                'USING psql_bm25s '
                '((psql_bm25s_tokenize_text('
                "COALESCE(abstract_text, ''), true, NULL, false, true"
                "))) WHERE btrim(COALESCE(abstract_text, '')) <> ''"
            ),
        ],
    ),
    (
        'ts_pubmed_article_introductions_bm25_idx',
        [
            'DROP INDEX IF EXISTS '
            'pubmed.ts_pubmed_article_introductions_bm25_idx',
            (
                'CREATE INDEX ts_pubmed_article_introductions_bm25_idx '
                'ON pubmed.ts_pubmed_article_introductions '
                'USING psql_bm25s '
                '((psql_bm25s_tokenize_text('
                "COALESCE(introduction_text, ''), true, NULL, false, true"
                "))) WHERE btrim(COALESCE(introduction_text, '')) <> ''"
            ),
        ],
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
    print('Rebuilding psql_bm25s indexes for PubMed ts tables...')
    try:
        psql.execute('CREATE EXTENSION IF NOT EXISTS psql_bm25s')
        for index_name, statements in INDEX_STATEMENTS:
            try:
                for statement in statements:
                    print(f'Executing for {index_name}: {statement}')
                    psql.execute(statement)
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
