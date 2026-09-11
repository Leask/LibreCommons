"""Build isolated policy release indexes on the AWS primary, not Elm.

Does not publish/rename serving tables. Names and contract are intentionally
identical to bootstrap after the separate, validated promotion step.
"""

import argparse

import psycopg
from psycopg import sql


CORPORA = (
    'ca',
    'wa',
    'fl',
    'us',
    'miami',
    'miami_dade',
    'sg',
    'uk',
    'kz',
    'eaeu',
    'eu',
    'unsc',
)
RELEASE = 'r260908'


def build(conn, corpus):
    if conn.execute('SELECT pg_is_in_recovery()').fetchone()[0]:
        raise RuntimeError('Build on primary only')
    docs = f'data_policy_{corpus}_{RELEASE}'
    chunks = f'data_policy_{corpus}_chunks_{RELEASE}'
    doc_id = f'policy_{corpus}_doc_id'
    # Large offline SAE builds can legitimately exceed a day. Monitor these
    # isolated candidates externally instead of rolling back hours of work
    # at an arbitrary deadline. This setting applies to this connection only;
    # normal API timeouts and the short DDL lock wait remain unchanged.
    conn.execute('SET statement_timeout=0')
    conn.execute("SET lock_timeout='5s'")
    conn.execute("SET application_name='commons_policy_release_build'")
    columns = {
        row[0]
        for row in conn.execute(
            """
        SELECT column_name FROM information_schema.columns
        WHERE table_schema='commons' AND table_name=%s
    """,
            (chunks,),
        )
    }
    if 'doc_id' in columns:
        conn.execute(
            sql.SQL('ALTER TABLE commons.{} RENAME COLUMN doc_id TO {}').format(
                sql.Identifier(chunks), sql.Identifier(doc_id)
            )
        )
    elif doc_id not in columns:
        raise RuntimeError(f'Missing chunk document column: {chunks}')
    for relation, expression, suffix in (
        (docs, 'PRIMARY KEY(id)', 'pkey'),
        (docs, 'UNIQUE(jurisdiction_id,canonical_key)', 'identity_key'),
        (chunks, 'PRIMARY KEY(id)', 'pkey'),
        (chunks, f'UNIQUE({doc_id},ordinal)', 'ordinal_key'),
        (
            chunks,
            f'FOREIGN KEY({doc_id}) REFERENCES commons.{docs}(id) ON DELETE CASCADE',
            'doc_fkey',
        ),
    ):
        name = f'{relation}_{suffix}'
        found = conn.execute(
            'SELECT 1 FROM pg_constraint WHERE conrelid=%s::regclass AND conname=%s',
            (f'commons.{relation}', name),
        ).fetchone()
        if not found:
            conn.execute(
                sql.SQL('ALTER TABLE commons.{} ADD CONSTRAINT {} {}').format(
                    sql.Identifier(relation), sql.Identifier(name), sql.SQL(expression)
                )
            )
    conn.execute(
        sql.SQL('CREATE INDEX IF NOT EXISTS {} ON commons.{}(publish_date)').format(
            sql.Identifier(f'data_policy_{corpus}__publish_date__{RELEASE}_idx'),
            sql.Identifier(docs),
        )
    )
    conn.commit()
    for relation, fields, include, field_aware, kind, predicate, preload in (
        (
            docs,
            'title,description',
            '',
            True,
            'doc',
            "btrim(coalesce(title,''))<>'' OR btrim(coalesce(description,''))<>''",
            50,
        ),
        (
            chunks,
            'content',
            f'INCLUDE ({doc_id})',
            False,
            'chunk',
            "btrim(coalesce(content,''))<>''",
            80,
        ),
    ):
        name = f'data_policy_{corpus}__{kind}__{RELEASE}_idx'
        existing = conn.execute(
            'SELECT to_regclass(%s)', (f'commons.{name}',)
        ).fetchone()[0]
        if not existing:
            print(f'Building commons.{name}', flush=True)
            query = sql.SQL(
                'CREATE INDEX {} ON commons.{} USING ii42 ({}) {} '
                'WITH(sae=true,consistency=eventual,runtime_precision=fp16,'
                'semantic_impact_precision=u8,semantic_alpha_mass=0.50,'
                'auto_preload={} {}) WHERE {}'
            ).format(
                sql.Identifier(name),
                sql.Identifier(relation),
                sql.SQL(fields),
                sql.SQL(include),
                sql.Literal(preload),
                sql.SQL(',field_aware=true' if field_aware else ''),
                sql.SQL(predicate),
            )
            conn.execute(query)
            conn.commit()
        status = conn.execute(
            'SELECT ii42_index_status(%s::regclass)', (f'commons.{name}',)
        ).fetchone()[0]
        if not all(
            status.get(key) is True
            for key in ('query_ready', 'index_valid', 'index_ready')
        ):
            raise RuntimeError(f'Index not ready: {name}')
        print(f'Ready commons.{name}', flush=True)
    for relation in (docs, chunks):
        conn.execute(sql.SQL('ANALYZE commons.{}').format(sql.Identifier(relation)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--corpus', required=True, choices=CORPORA)
    args = parser.parse_args()
    with psycopg.connect(dbname='ii_dev') as connection:
        build(connection, args.corpus)
