"""Correct reviewed publisher scope in unpublished Florida release candidates.

The source's mixed business-support collection was labelled Miami-Dade even
for statewide publishers and a Miami DDA grant. Move the selected document
and its existing chunks together, preserving UUIDs, full text and provenance.
Default is read-only planning. --apply changes only release-suffixed tables;
--live-dimensions also adds the three reviewed publishers on the AWS primary.
"""

import argparse
from collections import Counter
import json
from urllib.parse import urlsplit
from uuid import UUID, uuid5

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

if __package__:
    from .policy_release_build import RELEASE
else:
    from policy_release_build import RELEASE


NAMESPACE = UUID('b2f96701-aa9a-44ae-9608-98d63b73b191')
SOURCE_SLUG = 'business_support_official_supplement'
PUBLISHERS = {
    'floridasbdc.org': ('fl', 'US-FL', 'Florida SBDC Network'),
    'selectflorida.org': ('fl', 'US-FL', 'SelectFlorida'),
}
DDA_PATH = '/wp-content/uploads/2025/02/Incetive_program_onepager_B.pdf'
DDA_HASH = 'bf638b43fa9b851d9818c8f55caf90cd6ab9e3c323d4660cfdd52b955cf4bd6e'


def destination(row):
    extras = row.get('extras') or {}
    if extras.get('source_slug') != SOURCE_SLUG:
        return None
    try:
        url = urlsplit(extras.get('url') or '')
    except ValueError:
        return None
    if url.scheme not in ('http', 'https'):
        return None
    if extras.get('record_type') == 'document_page':
        return PUBLISHERS.get(url.hostname)
    if (
        url.hostname == 'www.strive305hub.com'
        and url.path == DDA_PATH
        and extras.get('record_type') == 'file_text'
        and bytes(row['text_sha256']).hex() == DDA_HASH
    ):
        return ('miami', 'US-FL-MIAMI', 'Miami Downtown Development Authority')
    return None


def table(name):
    return sql.Identifier('commons', f'{name}_{RELEASE}')


def columns(conn, name):
    return [
        row['attname']
        for row in conn.execute(
            'SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass '
            'AND attnum>0 AND NOT attisdropped ORDER BY attnum',
            (f'commons.{name}_{RELEASE}',),
        )
    ]


def add_publisher(conn, code, name, live_dimensions):
    jurisdiction = conn.execute(
        sql.SQL('SELECT id FROM {} WHERE code=%s').format(
            table('data_policy_jurisdiction')
        ),
        (code,),
    ).fetchone()['id']
    publisher = uuid5(NAMESPACE, f'reviewed-publisher:{code}:{name}')
    targets = [table('data_policy_issuing_body')]
    if live_dimensions:
        targets.append(sql.Identifier('commons', 'data_policy_issuing_body'))
    for target in targets:
        conn.execute(
            sql.SQL("""
            INSERT INTO {} (id,jurisdiction_id,kind,name,external_ids,extras)
            SELECT %s,%s,'other',%s,'{{}}',%s
            WHERE NOT EXISTS(SELECT 1 FROM {} WHERE id=%s)
        """).format(target, target),
            (
                publisher,
                jurisdiction,
                name,
                Jsonb({'release_review': 'Publisher identified from official content'}),
                publisher,
            ),
        )
        found = conn.execute(
            sql.SQL('SELECT jurisdiction_id,name FROM {} WHERE id=%s').format(target),
            (publisher,),
        ).fetchone()
        if found != {'jurisdiction_id': jurisdiction, 'name': name}:
            raise ValueError('Publisher identity collision')
    return jurisdiction, publisher


def repair(conn, *, apply=False, live_dimensions=False):
    if conn.execute('SELECT pg_is_in_recovery() AS standby').fetchone()['standby']:
        raise ValueError('Use the primary, never a physical standby')
    source_name = 'data_policy_miami_dade'
    selected = conn.execute(
        sql.SQL(
            "SELECT id,extras,text_sha256 FROM {} WHERE extras->>'source_slug'=%s"
        ).format(table(source_name)),
        (SOURCE_SLUG,),
    ).fetchall()
    groups = {}
    for row in selected:
        target = destination(row)
        if target:
            groups.setdefault(target, []).append(row['id'])
    print(
        json.dumps(
            {
                'action': 'apply' if apply else 'plan',
                'moves': {name: len(ids) for (_, _, name), ids in groups.items()},
            }
        ),
        flush=True,
    )
    if not apply or not groups:
        return
    archive = table('policy_scope_repaired_docs_miami_dade')
    conn.execute(
        sql.SQL('CREATE TABLE IF NOT EXISTS {} (LIKE {})').format(
            archive, table(source_name)
        )
    )
    affected = {'miami_dade'}
    totals = Counter()
    for (corpus, code, publisher_name), ids in groups.items():
        affected.add(corpus)
        doc_name = f'data_policy_{corpus}'
        chunk_name = f'{doc_name}_chunks'
        jurisdiction, publisher = add_publisher(
            conn, code, publisher_name, live_dimensions
        )
        conn.execute(
            sql.SQL(
                'INSERT INTO {} SELECT d.* FROM {} d WHERE d.id=ANY(%s) '
                'AND NOT EXISTS(SELECT 1 FROM {} a WHERE a.id=d.id)'
            ).format(archive, table(source_name), archive),
            (ids,),
        )
        conn.execute(
            sql.SQL("""
            INSERT INTO {target}
            SELECT (jsonb_populate_record(NULL::{target},to_jsonb(d) ||
                jsonb_build_object('jurisdiction_id',%s::uuid,
                    'issuing_body_id',%s::uuid,'extras',d.extras ||
                    jsonb_build_object('release_scope_correction',%s::jsonb)))).*
            FROM {source} d WHERE d.id=ANY(%s)
        """).format(target=table(doc_name), source=table(source_name)),
            (
                jurisdiction,
                publisher,
                Jsonb(
                    {
                        'from_corpus': 'US-FL-MIAMI-DADE',
                        'to_corpus': code,
                        'reason': 'reviewed official publisher and program scope',
                    }
                ),
                ids,
            ),
        )
        chunk_columns = columns(conn, chunk_name)
        old_columns = columns(conn, f'{source_name}_chunks')
        target_fk = 'doc_id' if 'doc_id' in chunk_columns else f'policy_{corpus}_doc_id'
        source_fk = 'doc_id' if 'doc_id' in old_columns else 'policy_miami_dade_doc_id'
        # The release's source-slug trigger understands stable table names.
        # Pause only that trigger transactionally for this candidate COPY.
        # FK and all other constraints remain enabled. A failure rolls back DDL.
        trigger = conn.execute(
            'SELECT tgenabled FROM pg_trigger WHERE tgrelid=%s::regclass '
            "AND tgname='set_slug_trg' AND NOT tgisinternal",
            (f'commons.{chunk_name}_{RELEASE}',),
        ).fetchone()
        if trigger:
            if trigger['tgenabled'] != 'O':
                raise ValueError('Unexpected candidate trigger state')
            conn.execute(
                sql.SQL('ALTER TABLE {} DISABLE TRIGGER set_slug_trg').format(
                    table(chunk_name)
                )
            )
        inserted = conn.execute(
            sql.SQL('INSERT INTO {} ({}) SELECT {} FROM {} WHERE {}=ANY(%s)').format(
                table(chunk_name),
                sql.SQL(',').join(map(sql.Identifier, chunk_columns)),
                sql.SQL(',').join(
                    sql.Identifier(source_fk if name == target_fk else name)
                    for name in chunk_columns
                ),
                table(f'{source_name}_chunks'),
                sql.Identifier(source_fk),
            ),
            (ids,),
        ).rowcount
        if trigger:
            conn.execute(
                sql.SQL('ALTER TABLE {} ENABLE TRIGGER set_slug_trg').format(
                    table(chunk_name)
                )
            )
        deleted = conn.execute(
            sql.SQL('DELETE FROM {} WHERE {}=ANY(%s)').format(
                table(f'{source_name}_chunks'), sql.Identifier(source_fk)
            ),
            (ids,),
        ).rowcount
        if deleted != inserted:
            raise ValueError('Moved chunk count mismatch')
        removed = conn.execute(
            sql.SQL('DELETE FROM {} WHERE id=ANY(%s)').format(table(source_name)),
            (ids,),
        ).rowcount
        if removed != len(ids):
            raise ValueError('Moved document count mismatch')
        totals['documents'] += removed
        totals['chunks'] += inserted
    audit = f'commons.policy_release_audit_{RELEASE}'
    if conn.execute('SELECT to_regclass(%s) AS name', (audit,)).fetchone()['name']:
        conn.execute(
            sql.SQL('DELETE FROM {} WHERE source_schema=ANY(%s)').format(
                table('policy_release_audit')
            ),
            (
                [
                    f'{kind}:{corpus}'
                    for corpus in affected
                    for kind in ('validated', 'quality')
                ],
            ),
        )
    print(json.dumps({'moved': dict(totals), 'affected': sorted(affected)}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--apply', action='store_true')
    action.add_argument(
        '--check', action='store_true', help='Exercise writes, then roll back'
    )
    parser.add_argument('--live-dimensions', action='store_true')
    args = parser.parse_args()
    with psycopg.connect(dbname='ii_dev', row_factory=dict_row) as connection:
        connection.execute("SET application_name='commons_release_scope_review'")
        connection.execute("SET lock_timeout='5s'")
        connection.execute("SET statement_timeout='10min'")
        repair(
            connection,
            apply=args.apply or args.check,
            live_dimensions=args.live_dimensions,
        )
        if args.check:
            connection.rollback()
            print('PASS: reviewed moves exercised and rolled back', flush=True)
