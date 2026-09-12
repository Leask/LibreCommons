"""Prepare relations and atomically promote a verified policy release.

Run on the AWS primary. --dimensions merges provenance dimensions without
overwriting existing identities. --prepare adds relational constraints and
ownership to a candidate. --publish is deliberately separate, validates all
candidate roots, checks replication, and preserves old tables for rollback.
"""

import argparse
import json
from pathlib import Path
import time

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

if __package__:
    from .policy_release_manifest import verify_manifest
else:
    from policy_release_manifest import verify_manifest


RELEASE = 'r260908'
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


def relation(name):
    return sql.Identifier('commons', name)


def dimensions(conn):
    for kind, natural_key in (
        ('jurisdiction', 'code'),
        ('issuing_body', None),
        ('source', 'slug'),
    ):
        name = f'data_policy_{kind}'
        existing = {
            str(r['id']): r
            for r in conn.execute(sql.SQL('SELECT * FROM {}').format(relation(name)))
        }
        rows = conn.execute(
            sql.SQL('SELECT * FROM {}').format(relation(f'{name}_{RELEASE}'))
        ).fetchall()
        pending = []
        for row in rows:
            found = existing.get(str(row['id']))
            if found:
                keys = (
                    (natural_key,)
                    if natural_key
                    else ('jurisdiction_id', 'kind', 'name')
                )
                if any(str(found[k]) != str(row[k]) for k in keys):
                    raise ValueError(f'Dimension identity changed: {kind} {row["id"]}')
            else:
                if natural_key and any(
                    r[natural_key] == row[natural_key] for r in existing.values()
                ):
                    raise ValueError(
                        f'Dimension natural key collision: {kind} {row[natural_key]}'
                    )
                pending.append(row)
        count = 0
        while pending:
            ready = [
                r
                for r in pending
                if kind != 'jurisdiction'
                or r['parent_id'] is None
                or str(r['parent_id']) in existing
            ]
            if not ready:
                raise ValueError('Unresolved jurisdiction parent relationship')
            for row in ready:
                payload = json.loads(json.dumps(row, default=str))
                conn.execute(
                    sql.SQL(
                        'INSERT INTO {} SELECT * FROM jsonb_populate_record(NULL::{},%s)'
                    ).format(relation(name), relation(name)),
                    (Jsonb(payload),),
                )
                existing[str(row['id'])] = row
                pending.remove(row)
                count += 1
        print(f'Dimension {kind}: {count} new rows', flush=True)


def prepare(conn, corpus):
    docs = f'data_policy_{corpus}_{RELEASE}'
    chunks = f'data_policy_{corpus}_chunks_{RELEASE}'
    for column, target in (
        ('jurisdiction_id', 'data_policy_jurisdiction'),
        ('issuing_body_id', 'data_policy_issuing_body'),
        ('origin_source_id', 'data_policy_source'),
    ):
        name = f'{docs}_{column}_fkey'
        found = conn.execute(
            'SELECT 1 FROM pg_constraint WHERE conrelid=%s::regclass AND conname=%s',
            (f'commons.{docs}', name),
        ).fetchone()
        if not found:
            conn.execute(
                sql.SQL(
                    'ALTER TABLE {} ADD CONSTRAINT {} FOREIGN KEY({}) '
                    'REFERENCES {}(id) NOT VALID'
                ).format(
                    relation(docs),
                    sql.Identifier(name),
                    sql.Identifier(column),
                    relation(target),
                )
            )
        conn.execute(
            sql.SQL('ALTER TABLE {} VALIDATE CONSTRAINT {}').format(
                relation(docs),
                sql.Identifier(name),
            )
        )
        conn.execute(
            sql.SQL('CREATE INDEX IF NOT EXISTS {} ON {}({})').format(
                sql.Identifier(f'{docs}_{column}_idx'),
                relation(docs),
                sql.Identifier(column),
            )
        )
    conn.execute(
        sql.SQL(
            'ALTER TABLE {} ALTER COLUMN id SET DEFAULT gen_random_uuid(), '
            "ALTER COLUMN extras SET DEFAULT '{{}}'::jsonb"
        ).format(relation(chunks))
    )
    for suffix, event, function in (
        (
            'content_chars_trg',
            'BEFORE INSERT OR UPDATE OF content',
            'set_chunk_content_chars',
        ),
        ('set_slug_trg', 'BEFORE INSERT', 'set_chunk_source_slug'),
        ('updated_at_trg', 'BEFORE UPDATE', 'set_policy_ca_chunks_updated_at'),
    ):
        # Source-slug trigger derives its table name; it starts receiving writes
        # only after publication renames the candidate to the stable name.
        conn.execute(
            sql.SQL(
                'CREATE OR REPLACE TRIGGER {} {} ON {} '
                'FOR EACH ROW EXECUTE FUNCTION commons.{}()'
            ).format(
                sql.Identifier(suffix),
                sql.SQL(event),
                relation(chunks),
                sql.Identifier(function),
            )
        )
    for name in (docs, chunks):
        conn.execute(sql.SQL('ALTER TABLE {} OWNER TO kalos').format(relation(name)))
    print(f'Prepared relationships/ownership: {corpus}', flush=True)


def assert_ready(conn, corpus):
    for kind in ('doc', 'chunk'):
        name = f'commons.data_policy_{corpus}__{kind}__{RELEASE}_idx'
        status = conn.execute(
            'SELECT ii42_index_status(%s::regclass) AS status', (name,)
        ).fetchone()['status']
        if not all(
            status.get(key) is True
            for key in (
                'index_valid',
                'index_ready',
                'query_ready',
                'performance_ready',
            )
        ):
            raise RuntimeError(f'Index is not publishable: {name}')
        semantic = status['generation']['delta']['semantic_completion']
        if not semantic['converged'] or semantic['pending'] != 0:
            raise RuntimeError(f'SAE work still pending: {name}')


def rename(conn, kind, old_name, new_name):
    if kind not in ('TABLE', 'INDEX'):
        raise ValueError('Unsupported rename object')
    if max(len(old_name.encode()), len(new_name.encode())) > 63:
        raise ValueError('Refuse PostgreSQL identifier truncation')
    oid = conn.execute(
        'SELECT %s::regclass::oid AS oid', (f'commons.{old_name}',)
    ).fetchone()['oid']
    conn.execute(
        sql.SQL('ALTER {} {} RENAME TO {}').format(
            sql.SQL(kind),
            relation(old_name),
            sql.Identifier(new_name),
        )
    )
    conn.execute(
        sql.SQL(
            'INSERT INTO {} (kind,object_oid,old_name,new_name) VALUES (%s,%s,%s,%s)'
        ).format(relation(f'policy_release_renames_{RELEASE}')),
        (kind, oid, old_name, new_name),
    )


def rollback(conn):
    """Reverse this release's recorded renames; retain all candidate data."""
    entries = conn.execute(
        sql.SQL('SELECT * FROM {} ORDER BY ordinal DESC').format(
            relation(f'policy_release_renames_{RELEASE}')
        )
    ).fetchall()
    if not entries:
        raise RuntimeError('No published rename log exists')
    for entry in entries:
        current = conn.execute(
            'SELECT %s::oid::regclass::text AS name', (entry['object_oid'],)
        ).fetchone()['name']
        if current != f'commons.{entry["new_name"]}':
            raise RuntimeError(
                f'Rename state changed; refuse automatic rollback: {current}'
            )
        conn.execute(
            sql.SQL('ALTER {} {} RENAME TO {}').format(
                sql.SQL(entry['kind']),
                relation(entry['new_name']),
                sql.Identifier(entry['old_name']),
            )
        )
    conn.execute(
        sql.SQL('ALTER TABLE {} RENAME TO {}').format(
            relation(f'policy_release_renames_{RELEASE}'),
            sql.Identifier(f'policy_release_rollback_{RELEASE}'),
        )
    )
    print(
        'Rolled back names atomically; released candidates and audit retained',
        flush=True,
    )


def publish(conn, manifest):
    # A validated archive followed by quarantine patches is publishable only
    # if it still matches the final, quality-cleared source manifest.
    verify_manifest(conn, manifest, CORPORA)
    for corpus in CORPORA:
        assert_ready(conn, corpus)
        docs = f'commons.data_policy_{corpus}_{RELEASE}'
        chunks = f'commons.data_policy_{corpus}_chunks_{RELEASE}'
        constraints = conn.execute(
            'SELECT count(*) AS n,bool_and(convalidated) AS valid '
            "FROM pg_constraint WHERE conrelid=ANY(%s::regclass[]) AND contype='f'",
            ([docs, chunks],),
        ).fetchone()
        if constraints['n'] != 4 or constraints['valid'] is not True:
            raise RuntimeError(f'Missing/unvalidated relationships: {corpus}')
    fence = conn.execute('SELECT pg_current_wal_lsn() AS lsn').fetchone()['lsn']
    conn.commit()
    deadline = time.monotonic() + 300
    while True:
        rows = conn.execute(
            'SELECT state,replay_lsn >= %s::pg_lsn AS caught_up FROM pg_stat_replication',
            (fence,),
        ).fetchall()
        conn.commit()
        if rows and all(r['state'] == 'streaming' and r['caught_up'] for r in rows):
            break
        if time.monotonic() >= deadline:
            raise RuntimeError(
                'Standby has not replayed the completed candidate builds'
            )
        time.sleep(2)
    conn.execute("SET lock_timeout='5s'")
    promote_names(conn)
    conn.commit()
    print(
        'Published atomically; previous serving tables retained for rollback',
        flush=True,
    )
    print(
        'Publication WAL fence:',
        conn.execute('SELECT pg_current_wal_lsn() AS lsn').fetchone()['lsn'],
        flush=True,
    )


def promote_names(conn):
    """Transactional name switch, separated for isolated rollback testing.

    Production callers must use publish(), which checks readiness, foreign
    keys and replication first. This function does not commit the transaction.
    """
    conn.execute(
        sql.SQL(
            'CREATE TABLE {} ('
            'ordinal bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,'
            'kind text NOT NULL,object_oid oid NOT NULL,'
            'old_name text NOT NULL,new_name text NOT NULL)'
        ).format(relation(f'policy_release_renames_{RELEASE}'))
    )
    # All names switch in one transaction, including indexes. No DROP/CASCADE.
    for corpus in CORPORA:
        for suffix in ('', '_chunks'):
            stable = f'data_policy_{corpus}{suffix}'
            oid = conn.execute(
                'SELECT to_regclass(%s)::oid AS oid', (f'commons.{stable}',)
            ).fetchone()['oid']
            if oid:
                # Explicitly refuse unexpected views/external FK consumers.
                dependents = conn.execute(
                    """
                    SELECT conrelid::regclass::text AS consumer FROM pg_constraint
                    WHERE confrelid=%s AND conrelid<>%s
                """,
                    (oid, oid),
                ).fetchall()
                permitted = (
                    {f'commons.data_policy_{corpus}_chunks'} if not suffix else set()
                )
                if any(r['consumer'] not in permitted for r in dependents):
                    raise RuntimeError(
                        f'Unexpected FK consumers of {stable}: {dependents}'
                    )
                if conn.execute(
                    """
                    SELECT 1 FROM pg_depend d JOIN pg_rewrite r ON r.oid=d.objid
                    WHERE d.refobjid=%s AND r.ev_class<>%s LIMIT 1
                """,
                    (oid, oid),
                ).fetchone():
                    raise RuntimeError(
                        f'View depends on {stable}; review its cutover explicitly'
                    )
                indexes = conn.execute(
                    'SELECT indexrelid,c.relname AS name FROM pg_index '
                    'JOIN pg_class c ON c.oid=indexrelid WHERE indrelid=%s',
                    (oid,),
                ).fetchall()
                for index in indexes:
                    rename(
                        conn,
                        'INDEX',
                        index['name'],
                        f'previous_{index["indexrelid"]}_{RELEASE}',
                    )
                rename(conn, 'TABLE', stable, f'{stable}_previous_{RELEASE}')
            rename(conn, 'TABLE', f'{stable}_{RELEASE}', stable)
        for kind, stable_index in (
            ('doc', f'data_policy_{corpus}__title_description__field_aware_bm25_idx'),
            ('chunk', f'data_policy_{corpus}_chunks__content__bm25_idx'),
        ):
            rename(
                conn,
                'INDEX',
                f'data_policy_{corpus}__{kind}__{RELEASE}_idx',
                stable_index,
            )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--dimensions', action='store_true')
    action.add_argument('--prepare', choices=CORPORA)
    action.add_argument('--publish', action='store_true')
    action.add_argument('--rollback', action='store_true')
    parser.add_argument('--manifest', type=Path)
    args = parser.parse_args()
    with psycopg.connect(dbname='ii_dev', row_factory=dict_row) as connection:
        if connection.execute('SELECT pg_is_in_recovery() AS standby').fetchone()[
            'standby'
        ]:
            raise RuntimeError('Release writes belong on the primary only')
        connection.execute("SET application_name='commons_policy_release_publish'")
        connection.execute("SET lock_timeout='5s'")
        connection.execute("SET statement_timeout='1h'")
        if args.dimensions:
            dimensions(connection)
        elif args.prepare:
            prepare(connection, args.prepare)
        elif args.rollback:
            rollback(connection)
        else:
            if not args.manifest:
                raise ValueError('--publish requires the final source --manifest')
            publish(connection, json.loads(args.manifest.read_text()))
