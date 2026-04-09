from __future__ import annotations

import argparse
from pathlib import Path

from dotenv import dotenv_values
import psycopg


SCRIPT_PATH = Path(__file__).with_suffix('.sql')

DRY_RUN_MESSAGE = '''
PubMed rebuild-and-swap migration is ready.

This migration does not perform in-place updates on
`pubmed.ts_pubmed_articles.vector`.

It rebuilds `pubmed.ts_pubmed_articles` into a replacement table, fills the
paper-level vector during `INSERT ... SELECT`, prebuilds indexes, then swaps
the rebuilt table into place and rebinds foreign keys/materialized views.

Use `--execute` to run:
  /Users/leask/Documents/II/commons-dev/scripts/migrate_pubmed_unified_vector.sql
'''.strip()


def load_sql() -> str:
    return SCRIPT_PATH.read_text(encoding='utf-8')


def connect() -> psycopg.Connection:
    cfg = dotenv_values('/Users/leask/Documents/II/commons-dev/.env')
    return psycopg.connect(
        host=cfg['POSTGRES_HOST'],
        port=cfg['POSTGRES_PORT'],
        user=cfg['POSTGRES_USER'],
        password=cfg['POSTGRES_PASSWORD'],
        dbname=cfg['POSTGRES_DB'],
    )


def execute_sql(sql_text: str) -> None:
    with connect() as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(sql_text)


def main() -> None:
    parser = argparse.ArgumentParser(
        description='Run the PubMed unified-vector rebuild-and-swap migration.',
    )
    parser.add_argument(
        '--execute',
        action='store_true',
        help='Execute the rebuild-and-swap SQL against the configured DB.',
    )
    args = parser.parse_args()

    sql_text = load_sql()
    if not args.execute:
        print(DRY_RUN_MESSAGE)
        print()
        print(f'SQL file: {SCRIPT_PATH}')
        print(f'Bytes: {len(sql_text.encode("utf-8"))}')
        return

    execute_sql(sql_text)
    print('PubMed unified-vector rebuild-and-swap completed.')


if __name__ == '__main__':
    main()
