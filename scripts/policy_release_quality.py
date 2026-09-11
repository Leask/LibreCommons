"""Conservative offline text-quality audit of unpublished release candidates.

Samples the beginning and end without materializing giant source exports.
The default action reports corruption indicators. Explicit --quarantine
preserves reviewed corrupt records before removing unpublished candidates.
"""

import argparse
import json
import re

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

if __package__:
    from .policy_release_build import CORPORA, RELEASE
else:
    from policy_release_build import CORPORA, RELEASE


CONTROL = re.compile(r'[\x01-\x08\x0e-\x1f]')
CID = re.compile(r'\(cid:\d+\)')


def corruption_reason(text):
    if not text.strip():
        return 'whitespace_only'
    control = len(CONTROL.findall(text))
    if control >= 20 and control / len(text) > 0.05:
        return 'unmapped_control_glyphs'
    glyphs = CID.findall(text)
    if len(glyphs) >= 30 and sum(map(len, glyphs)) / len(text) > 0.20:
        return 'unmapped_cid_glyphs'
    if text.count('\ufffd') >= 20 and text.count('\ufffd') / len(text) > 0.10:
        return 'unicode_replacement_corruption'
    return None


def content_record_reason(record_type):
    # The source importer renders crawl-queue metadata as text. A queued URL
    # is not the fetched document, even if that metadata is nonempty.
    if record_type == 'discovered_file':
        return 'unfetched_file_reference'
    return None


def audit(conn, corpus):
    conn.execute(
        sql.SQL("""
        CREATE TABLE IF NOT EXISTS commons.policy_quality_audit_{} (
            corpus text NOT NULL,id uuid NOT NULL,text_sha256 bytea NOT NULL,
            reason text NOT NULL, title text, PRIMARY KEY(corpus,id))
    """).format(sql.SQL(RELEASE))
    )
    # This table is only a small diagnostic artifact; source and candidates
    # are read-only. A rerun replaces this corpus's previous audit findings.
    conn.execute(
        sql.SQL('DELETE FROM commons.{} WHERE corpus=%s').format(
            sql.Identifier(f'policy_quality_audit_{RELEASE}')
        ),
        (corpus,),
    )
    bad = []
    count = 0
    with conn.cursor(name='release_quality_scan') as cursor:
        cursor.itersize = 500
        cursor.execute(
            sql.SQL("""
            SELECT id,title,text_sha256,extras->>'record_type' AS record_type,
                CASE WHEN length(text_content)<=8192
                THEN text_content ELSE left(text_content,4096)||right(text_content,4096)
                END AS sample FROM commons.{}
        """).format(sql.Identifier(f'data_policy_{corpus}_{RELEASE}'))
        )
        for row in cursor:
            count += 1
            reason = content_record_reason(row['record_type']) or corruption_reason(
                row['sample']
            )
            if reason:
                bad.append(
                    (corpus, row['id'], row['text_sha256'], reason, row['title'])
                )
    with conn.cursor() as cursor:
        cursor.executemany(
            sql.SQL('INSERT INTO commons.{} VALUES (%s,%s,%s,%s,%s)').format(
                sql.Identifier(f'policy_quality_audit_{RELEASE}')
            ),
            bad,
        )
    print(
        json.dumps({'corpus': corpus, 'scanned': count, 'suspect': len(bad)}),
        flush=True,
    )
    conn.execute(
        sql.SQL("""
        INSERT INTO commons.{} (source_schema,document_count,notes)
        VALUES (%s,%s,%s) ON CONFLICT(source_schema) DO UPDATE
        SET document_count=excluded.document_count,notes=excluded.notes,
            imported_at=clock_timestamp()
    """).format(sql.Identifier(f'policy_release_audit_{RELEASE}')),
        (
            f'quality:{corpus}',
            count,
            json.dumps(
                {
                    'documents': count,
                    'suspect': len(bad),
                    'method': 'head_tail_4096_and_record_type',
                }
            ),
        ),
    )


def quarantine(conn, corpus):
    """Preserve verified corrupt candidates, then remove them and their chunks.

    Call only after reviewing the audit and checking alternative source texts.
    A digest match prevents applying stale findings to a repaired document.
    No serving table is touched: every target has the release suffix.
    """
    docs = f'data_policy_{corpus}_{RELEASE}'
    chunks = f'data_policy_{corpus}_chunks_{RELEASE}'
    rejected = f'policy_corrupt_docs_{corpus}_{RELEASE}'
    conn.execute(
        sql.SQL('CREATE TABLE IF NOT EXISTS commons.{} (LIKE commons.{})').format(
            sql.Identifier(rejected), sql.Identifier(docs)
        )
    )
    conn.execute(
        sql.SQL("""
        INSERT INTO commons.{rejected} SELECT d.* FROM commons.{docs} d
        JOIN commons.{audit} a ON a.id=d.id AND a.text_sha256=d.text_sha256
        WHERE a.corpus=%s AND NOT EXISTS(
            SELECT 1 FROM commons.{rejected} r WHERE r.id=d.id)
    """).format(
            rejected=sql.Identifier(rejected),
            docs=sql.Identifier(docs),
            audit=sql.Identifier(f'policy_quality_audit_{RELEASE}'),
        ),
        (corpus,),
    )
    columns = {
        r['attname']
        for r in conn.execute(
            'SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass '
            'AND attnum>0 AND NOT attisdropped',
            (f'commons.{chunks}',),
        )
    }
    fk = 'doc_id' if 'doc_id' in columns else f'policy_{corpus}_doc_id'
    removed_chunks = conn.execute(
        sql.SQL("""
        DELETE FROM commons.{chunks} c USING commons.{rejected} r,commons.{docs} d
        WHERE c.{fk}=r.id AND d.id=r.id AND d.text_sha256=r.text_sha256
    """).format(
            chunks=sql.Identifier(chunks),
            rejected=sql.Identifier(rejected),
            docs=sql.Identifier(docs),
            fk=sql.Identifier(fk),
        )
    ).rowcount
    removed = conn.execute(
        sql.SQL("""
        DELETE FROM commons.{docs} d USING commons.{rejected} r
        WHERE d.id=r.id AND d.text_sha256=r.text_sha256
    """).format(docs=sql.Identifier(docs), rejected=sql.Identifier(rejected))
    ).rowcount
    # Data changes invalidate the earlier byte/count verification on Elm.
    if conn.execute(
        'SELECT to_regclass(%s) AS name', (f'commons.policy_release_audit_{RELEASE}',)
    ).fetchone()['name']:
        conn.execute(
            sql.SQL('DELETE FROM commons.{} WHERE source_schema=ANY(%s)').format(
                sql.Identifier(f'policy_release_audit_{RELEASE}')
            ),
            ([f'validated:{corpus}', f'quality:{corpus}'],),
        )
    print(
        json.dumps(
            {'corpus': corpus, 'quarantined': removed, 'chunks_removed': removed_chunks}
        ),
        flush=True,
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('corpora', nargs='+', choices=CORPORA)
    parser.add_argument('--quarantine', action='store_true')
    args = parser.parse_args()
    with psycopg.connect(dbname='ii_dev', row_factory=dict_row) as conn:
        conn.execute("SET application_name='commons_release_quality'")
        conn.execute("SET lock_timeout='5s'")
        conn.execute("SET statement_timeout='2h'")
        for corpus in args.corpora:
            if args.quarantine:
                quarantine(conn, corpus)
            else:
                audit(conn, corpus)
            conn.commit()
