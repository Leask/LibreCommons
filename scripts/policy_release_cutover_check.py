"""Test real PostgreSQL rename/FK/rollback behavior in an isolated database."""

import argparse

import psycopg
from psycopg.rows import dict_row

import policy_release_publish as release


def check(dbname):
    if not dbname.startswith('commons_release_schema_'):
        raise ValueError('Use an isolated schema-test database')
    with psycopg.connect(dbname=dbname, row_factory=dict_row) as conn:
        release.CORPORA = ('probe',)
        # This test uses ordinary indexes: encoding readiness is checked
        # separately against the real candidate roots before publication.
        conn.execute('CREATE SCHEMA IF NOT EXISTS commons')
        for suffix in ('', f'_{release.RELEASE}'):
            docs = f'commons.data_policy_probe{suffix}'
            chunks = f'commons.data_policy_probe_chunks{suffix}'
            conn.execute(f'CREATE TABLE {docs}(id integer PRIMARY KEY)')
            conn.execute(
                f'CREATE TABLE {chunks}(id integer PRIMARY KEY, doc_id integer '
                f'REFERENCES {docs}(id) ON DELETE CASCADE)'
            )
            conn.execute(f'INSERT INTO {docs} VALUES (1)')
            conn.execute(f'INSERT INTO {chunks} VALUES (1,1)')
        for kind, suffix in (('doc', ''), ('chunk', '_chunks')):
            conn.execute(
                f'CREATE INDEX data_policy_probe__{kind}__'
                f'{release.RELEASE}_idx ON commons.data_policy_probe'
                f'{suffix}_{release.RELEASE}(id)'
            )
        before = conn.execute(
            "SELECT 'commons.data_policy_probe'::regclass::oid AS old, "
            f"'commons.data_policy_probe_{release.RELEASE}'::regclass::oid AS new"
        ).fetchone()
        release.promote_names(conn)
        after = conn.execute(
            "SELECT 'commons.data_policy_probe'::regclass::oid AS current"
        ).fetchone()
        assert after['current'] == before['new']
        target = conn.execute(
            'SELECT confrelid FROM pg_constraint '
            "WHERE conrelid='commons.data_policy_probe_chunks'::regclass "
            "AND contype='f'"
        ).fetchone()
        assert target['confrelid'] == before['new']
        conn.execute('DELETE FROM commons.data_policy_probe WHERE id=1')
        assert (
            conn.execute(
                'SELECT count(*) AS n FROM commons.data_policy_probe_chunks'
            ).fetchone()['n']
            == 0
        )
        # The retained prior generation was not cascaded into.
        assert (
            conn.execute(
                'SELECT count(*) AS n FROM commons.data_policy_probe_chunks'
                f'_previous_{release.RELEASE}'
            ).fetchone()['n']
            == 1
        )
        release.rollback(conn)
        assert (
            conn.execute(
                "SELECT 'commons.data_policy_probe'::regclass::oid AS current"
            ).fetchone()['current']
            == before['old']
        )
        conn.rollback()  # Discard the entire disposable test fixture.
    print('PASS: promotion, FK targets, cascade isolation and complete rename rollback')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dbname', required=True)
    check(parser.parse_args().dbname)
