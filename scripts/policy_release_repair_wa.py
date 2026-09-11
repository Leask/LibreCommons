"""Repair corrupt WA representations from exact-identity source alternatives.

No fuzzy title match or live-table write is permitted. --apply preserves the
rejected representation, keeps the published ID, and rechunks the selected
readable alternative. Default is an inspection-only dry run.
"""

import argparse
import hashlib
import json
from uuid import UUID, uuid5

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

if __package__:
    from .policy_release import split_text
    from .policy_release_quality import corruption_reason
else:
    from policy_release import split_text
    from policy_release_quality import corruption_reason


def repair(conn, apply=False):
    # Digest and ID equality are correlated. Materialize this small identity
    # set and give PostgreSQL real statistics before the streaming source join;
    # otherwise a cursor can rescan the entire source once per suspect row.
    conn.execute("""
        CREATE TEMP TABLE wa_corrupt_identity ON COMMIT DROP AS
        SELECT d.id,d.jurisdiction_id,d.canonical_key,d.text_sha256
        FROM commons.policy_quality_audit_r260908 a
        JOIN commons.data_policy_wa_r260908 d ON d.id=a.id
            AND d.text_sha256=a.text_sha256 WHERE a.corpus='wa'
    """)
    conn.execute('ANALYZE wa_corrupt_identity')
    choices = []
    with conn.cursor(name='wa_readable_alternatives') as cursor:
        cursor.itersize = 10
        cursor.execute("""
            SELECT d.id,to_jsonb(c) AS alternative
            FROM wa_corrupt_identity d
            JOIN commons.policy_candidate_us_wa_r260908 c
                ON c.jurisdiction_id=d.jurisdiction_id
                AND c.canonical_key=d.canonical_key
            WHERE c.text_sha256<>d.text_sha256
        """)
        for row in cursor:
            alternative = row['alternative']
            text = alternative['text_content']
            sample = text if len(text) <= 8192 else text[:4096] + text[-4096:]
            if corruption_reason(sample):
                continue
            alternative['id'] = str(row['id'])
            alternative['extras']['release_representation_repair'] = {
                'reason': 'unreadable_original_same_canonical_identity',
                'audit_table': 'policy_repaired_docs_wa_r260908',
            }
            choices.append(alternative)
    print(
        json.dumps(
            {'readable_same_identity_alternatives': len(choices), 'apply': apply}
        ),
        flush=True,
    )
    if not apply or not choices:
        return
    if len({row['id'] for row in choices}) != len(choices):
        raise RuntimeError('Ambiguous same-identity repair candidates')
    conn.execute("""
        CREATE TABLE IF NOT EXISTS commons.policy_repaired_docs_wa_r260908
        (LIKE commons.data_policy_wa_r260908)
    """)
    ids = [UUID(row['id']) for row in choices]
    conn.execute(
        """
        INSERT INTO commons.policy_repaired_docs_wa_r260908 SELECT d.*
        FROM commons.data_policy_wa_r260908 d WHERE d.id=ANY(%s)
        AND NOT EXISTS (SELECT 1 FROM commons.policy_repaired_docs_wa_r260908 r
                        WHERE r.id=d.id)
    """,
        (ids,),
    )
    columns = [
        row['attname']
        for row in conn.execute("""
        SELECT attname FROM pg_attribute
        WHERE attrelid='commons.data_policy_wa_r260908'::regclass
            AND attnum>0 AND NOT attisdropped ORDER BY attnum
    """)
    ]
    names = sql.SQL(',').join(map(sql.Identifier, columns))
    conn.execute(
        'CREATE TEMP TABLE wa_repair_selected '
        '(LIKE commons.data_policy_wa_r260908) ON COMMIT DROP'
    )
    for row in choices:
        conn.execute(
            'INSERT INTO wa_repair_selected SELECT * FROM '
            'jsonb_populate_record(NULL::commons.data_policy_wa_r260908,%s)',
            (Jsonb(row),),
        )
    conn.execute('ANALYZE wa_repair_selected')
    replacements = sql.SQL(',').join(
        sql.SQL('r.{}').format(sql.Identifier(name)) for name in columns
    )
    conn.execute(
        sql.SQL("""
        UPDATE commons.data_policy_wa_r260908 d SET ({fields})=({replacements})
        FROM wa_repair_selected r WHERE d.id=r.id
    """).format(fields=names, replacements=replacements)
    )
    conn.execute(
        'DELETE FROM commons.data_policy_wa_chunks_r260908 WHERE doc_id=ANY(%s)', (ids,)
    )
    sources = {
        str(row['id']): row['slug']
        for row in conn.execute(
            'SELECT id,slug FROM commons.data_policy_source_r260908'
        )
    }
    with conn.cursor().copy("""
        COPY commons.data_policy_wa_chunks_r260908
        (id,doc_id,ordinal,char_start,char_end,heading_path,
         content,extras,source_slug,content_chars) FROM STDIN
    """) as copy:
        for row in choices:
            doc_id = UUID(row['id'])
            for ordinal, (start, end, content) in enumerate(
                split_text(row['text_content'])
            ):
                chunk_id = uuid5(
                    doc_id,
                    f'{start}:{end}:{hashlib.sha256(content.encode()).hexdigest()}',
                )
                copy.write_row(
                    (
                        chunk_id,
                        doc_id,
                        ordinal,
                        start,
                        end,
                        None,
                        content,
                        Jsonb({}),
                        sources.get(row['origin_source_id']),
                        len(content),
                    )
                )
    conn.execute(
        'DELETE FROM commons.policy_release_audit_r260908 '
        "WHERE source_schema IN ('validated:wa','quality:wa')"
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    with psycopg.connect(dbname='ii_dev', row_factory=dict_row) as connection:
        connection.execute("SET application_name='commons_release_wa_repair'")
        connection.execute("SET statement_timeout='30min'")
        connection.execute("SET lock_timeout='5s'")
        repair(connection, args.apply)
