"""Exercise new policy bootstrap DDL in a disposable, already-created DB."""

import argparse
from pathlib import Path

import psycopg
from psycopg import sql


def verify_triggers(conn):
    corpora = (
        'fl',
        'miami',
        'miami_dade',
        'us',
        'sg',
        'uk',
        'kz',
        'eaeu',
        'eu',
        'unsc',
    )
    conn.execute("""
        INSERT INTO commons.data_policy_source(id,name,slug,access_method)
        VALUES ('00000000-0000-0000-0000-000000000099',
                'Release trigger fixture','release-trigger-fixture','manual')
    """)
    for corpus in corpora:
        docs = sql.Identifier('commons', f'data_policy_{corpus}')
        chunks = sql.Identifier('commons', f'data_policy_{corpus}_chunks')
        conn.execute(
            sql.SQL('UPDATE {} SET origin_source_id=%s').format(docs),
            ('00000000-0000-0000-0000-000000000099',),
        )
        row = conn.execute(
            sql.SQL("""
            INSERT INTO {} ({},ordinal,char_start,char_end,content,content_chars)
            VALUES ('00000000-0000-0000-0000-000000000002',1,0,4,'Test',0)
            RETURNING id,content_chars,source_slug,updated_at
        """).format(chunks, sql.Identifier(f'policy_{corpus}_doc_id'))
        ).fetchone()
        assert row[1:3] == (4, 'release-trigger-fixture'), (corpus, row)
        updated = conn.execute(
            sql.SQL("""
            UPDATE {} SET content='Changed',updated_at='2000-01-01'
            WHERE id=%s RETURNING content_chars,updated_at
        """).format(chunks),
            (row[0],),
        ).fetchone()
        assert updated[0] == 7 and updated[1].year > 2000
    conn.rollback()
    print('PASS: insert/source-slug/content-length/update triggers in ten corpora')


def check(dbname, index_file):
    if not dbname.startswith('commons_release_schema_'):
        raise ValueError('Use an isolated schema-test database, never a serving DB')
    with psycopg.connect(dbname=dbname) as conn:
        conn.execute("SET statement_timeout='10min'")
        for dimension in ('jurisdiction', 'source', 'issuing_body'):
            conn.execute(
                sql.SQL('ALTER TABLE commons.{} ADD PRIMARY KEY(id)').format(
                    sql.Identifier(f'data_policy_{dimension}')
                )
            )
        conn.execute("""
            INSERT INTO commons.data_policy_jurisdiction
                (id,kind,path_label,code,code_canonical,name,jurisdiction_path)
            VALUES ('00000000-0000-0000-0000-000000000001','country',
                'test','TEST','TEST','Schema test','test')
        """)
        corpora = (
            'fl',
            'miami',
            'miami_dade',
            'us',
            'sg',
            'uk',
            'kz',
            'eaeu',
            'eu',
            'unsc',
        )
        content = (
            'A public procurement notice with documented eligibility requirements.'
        )
        for corpus in corpora:
            conn.execute(
                sql.SQL("""
                INSERT INTO commons.{} (id,jurisdiction_id,instrument,binding,
                    title,canonical_key,extractor,text_sha256,text_content)
                VALUES ('00000000-0000-0000-0000-000000000002',
                    '00000000-0000-0000-0000-000000000001','guidance','unknown',
                    'Procurement notice','schema-test','test',
                    sha256(convert_to(%s,'UTF8')),%s)
            """).format(sql.Identifier(f'data_policy_{corpus}')),
                (content, content),
            )
            conn.execute(
                sql.SQL("""
                INSERT INTO commons.{} (id,{},ordinal,char_start,char_end,
                    content,content_chars)
                VALUES ('00000000-0000-0000-0000-000000000003',
                    '00000000-0000-0000-0000-000000000002',0,0,%s,%s,%s)
            """).format(
                    sql.Identifier(f'data_policy_{corpus}_chunks'),
                    sql.Identifier(f'policy_{corpus}_doc_id'),
                ),
                (len(content), content, len(content)),
            )
        conn.commit()
        ddl = Path(index_file).read_text().split('DO $policy_indexes$', 1)[1]
        conn.execute('DO $policy_indexes$' + ddl)
        for corpus in corpora:
            name = f'commons.data_policy_{corpus}_chunks__content__bm25_idx'
            status = conn.execute(
                'SELECT ii42_index_status(%s::regclass)',
                (name,),
            ).fetchone()[0]
            assert status['query_ready'] is True, name
            # Exercise source-slug/content-length/update triggers after DDL.
            conn.execute(
                sql.SQL('UPDATE commons.{} SET content=content || %s').format(
                    sql.Identifier(f'data_policy_{corpus}_chunks')
                ),
                (' Extra.',),
            )
            assert conn.execute(
                sql.SQL(
                    'SELECT bool_and(content_chars=length(content)) FROM commons.{}'
                ).format(sql.Identifier(f'data_policy_{corpus}_chunks'))
            ).fetchone()[0]
        print('PASS: ten new policy table pairs, constraints, indexes and triggers')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dbname', required=True)
    parser.add_argument('--indexes', required=True)
    parser.add_argument('--triggers-only', action='store_true')
    args = parser.parse_args()
    if args.triggers_only:
        if not args.dbname.startswith('commons_release_schema_'):
            raise ValueError('Use an isolated schema-test database')
        with psycopg.connect(dbname=args.dbname) as connection:
            verify_triggers(connection)
    else:
        check(args.dbname, args.indexes)
