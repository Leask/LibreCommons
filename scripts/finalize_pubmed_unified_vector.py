from __future__ import annotations

import argparse
from pathlib import Path

from dotenv import dotenv_values
import psycopg


SCRIPT_PATH = Path(__file__).with_suffix('.sql')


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
        description='Finalize PubMed unified-vector post-cutover cleanup.',
    )
    parser.add_argument(
        '--execute',
        action='store_true',
        help='Execute the finalize SQL against the configured DB.',
    )
    args = parser.parse_args()

    sql_text = load_sql()
    if not args.execute:
        print('PubMed finalize script is ready.')
        print(f'SQL file: {SCRIPT_PATH}')
        print(f"Bytes: {len(sql_text.encode('utf-8'))}")
        return

    execute_sql(sql_text)
    print('PubMed unified-vector finalize completed.')


if __name__ == '__main__':
    main()
