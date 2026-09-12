"""Record source validation and verify the exact data selected for publication.

This complements SHA-256-verified archive transport, full source text/chunk
validation and quality review. The order-independent PostgreSQL fingerprints
detect stale quarantine patches; they are not cryptographic authenticity proofs.
Only release-suffixed tables are read. No serving data is changed.
"""

import argparse
import json
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

if __package__:
    from .policy_release_build import CORPORA, RELEASE
else:
    from policy_release_build import CORPORA, RELEASE


def fingerprint(conn, corpus):
    docs = f'commons.data_policy_{corpus}_{RELEASE}'
    chunks = f'commons.data_policy_{corpus}_chunks_{RELEASE}'
    columns = {
        row['attname']
        for row in conn.execute(
            'SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass '
            'AND attnum>0 AND NOT attisdropped',
            (chunks,),
        )
    }
    foreign_key = 'doc_id' if 'doc_id' in columns else f'policy_{corpus}_doc_id'
    document = conn.execute(
        sql.SQL("""
        SELECT count(*) AS count,
            COALESCE(sum(hashtextextended(jsonb_build_array(
                id,jurisdiction_id,canonical_key,language,
                encode(text_sha256,'hex'))::text,0)::numeric),0)::text AS digest
        FROM {}
    """).format(sql.Identifier(*docs.split('.')))
    ).fetchone()
    chunk = conn.execute(
        sql.SQL("""
        SELECT count(*) AS count,
            COALESCE(sum(hashtextextended(jsonb_build_array(
                id,{},ordinal,char_start,char_end,content)::text,0)::numeric),0)::text
            AS digest FROM {}
    """).format(
            sql.Identifier(foreign_key),
            sql.Identifier(*chunks.split('.')),
        )
    ).fetchone()
    return {'documents': document, 'chunks': chunk}


def export_manifest(conn, corpora):
    result = {'release': RELEASE, 'corpora': {}}
    for corpus in corpora:
        audit = {
            row['source_schema'].split(':')[0]: row['notes']
            for row in conn.execute(
                sql.SQL("""
                SELECT source_schema,notes FROM commons.{}
                WHERE source_schema=ANY(%s)
            """).format(sql.Identifier(f'policy_release_audit_{RELEASE}')),
                ([f'validated:{corpus}', f'quality:{corpus}'],),
            )
        }
        valid, quality = audit.get('validated', {}), audit.get('quality', {})
        if (
            not valid
            or quality.get('suspect') != 0
            or quality.get('documents') != valid['documents']
            or any(v for k, v in valid.items() if k not in ('documents', 'chunks'))
        ):
            raise RuntimeError(f'Corpus not cleared for release: {corpus}')
        measured = fingerprint(conn, corpus)
        if any(measured[k]['count'] != valid[k] for k in ('documents', 'chunks')):
            raise RuntimeError(f'Data changed after validation: {corpus}')
        result['corpora'][corpus] = {
            'fingerprint': measured,
            'validation': valid,
            'quality': quality,
        }
        print(f'Manifest verified on source: {corpus}', flush=True)
    return result


def verify_manifest(conn, manifest, corpora):
    if manifest.get('release') != RELEASE:
        raise RuntimeError('Wrong manifest release')
    for corpus in corpora:
        expected = manifest['corpora'][corpus]
        if expected['quality']['suspect'] != 0:
            raise RuntimeError(f'Unresolved quality findings: {corpus}')
        actual = fingerprint(conn, corpus)
        if actual != expected['fingerprint']:
            raise RuntimeError(f'Publication data differs from source: {corpus}')
        print(f'Publication data verified: {corpus}', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--export', type=Path)
    action.add_argument('--verify', type=Path)
    parser.add_argument('corpora', nargs='+', choices=CORPORA)
    args = parser.parse_args()
    with psycopg.connect(dbname='ii_dev', row_factory=dict_row) as conn:
        conn.execute("SET application_name='commons_release_manifest'")
        conn.execute("SET statement_timeout='2h'")
        if args.export:
            manifest = export_manifest(conn, args.corpora)
            args.export.write_text(json.dumps(manifest, indent=2) + '\n')
        else:
            verify_manifest(conn, json.loads(args.verify.read_text()), args.corpora)
