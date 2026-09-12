"""Transport validated release candidates and build only on the AWS primary.

Run from the release workstation. Existing destination tables cause a refusal;
resume their index build explicitly after inspecting the previous operation.
Source tables and validated archives are retained for rollback/audit.
"""

import argparse
import json
from pathlib import Path
import shlex
import subprocess

from scripts.policy_release_build import CORPORA, RELEASE


ELM = ['ssh', 'elm']
AWS = [
    'ssh',
    '-i',
    '/Users/leask/.ssh/commons-db-usw2.pem',
    'admin@100.113.213.102',
]
ARCHIVE = f'/Volumes/Calf/commons-policy-{RELEASE}'
DESTINATION = f'/data/commons-policy-{RELEASE}'
LOCAL = Path(f'/var/tmp/commons-policy-{RELEASE}')


def run(command, *, capture=False):
    return subprocess.run(
        command,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
    ).stdout


def remote(host, *command, capture=False):
    return run(host + [shlex.join(command)], capture=capture)


def query(host, statement):
    return remote(
        host,
        'sudo',
        '-n',
        '-u',
        'postgres',
        'psql',
        '-X',
        '-At',
        '-v',
        'ON_ERROR_STOP=1',
        '-d',
        'ii_dev',
        '-c',
        statement,
        capture=True,
    ).strip()


def ship(corpus):
    notes = query(
        ELM,
        (
            f'SELECT notes FROM commons.policy_release_audit_{RELEASE} '
            f"WHERE source_schema='validated:{corpus}'"
        ),
    )
    if not notes:
        raise RuntimeError(f'No validation record: {corpus}')
    expected = json.loads(notes)
    if any(v for k, v in expected.items() if k not in ('documents', 'chunks')):
        raise RuntimeError(f'Validation errors: {corpus}')
    quality = query(
        ELM,
        f'SELECT notes FROM commons.policy_release_audit_{RELEASE} '
        f"WHERE source_schema='quality:{corpus}'",
    )
    checked = json.loads(quality) if quality else {}
    if checked.get('suspect') != 0 or checked.get('documents') != expected['documents']:
        raise RuntimeError(f'Missing/current text-quality clearance: {corpus}')
    docs = f'commons.data_policy_{corpus}_{RELEASE}'
    chunks = f'commons.data_policy_{corpus}_chunks_{RELEASE}'
    exists = query(
        AWS,
        (
            f"SELECT to_regclass('{docs}') IS NOT NULL "
            f"OR to_regclass('{chunks}') IS NOT NULL"
        ),
    )
    if exists != 'f':
        raise RuntimeError(
            f'Destination already exists; inspect before resume: {corpus}'
        )
    remote(
        ELM,
        'sudo',
        '-n',
        '-u',
        'postgres',
        'pg_dump',
        '-d',
        'ii_dev',
        '--format=custom',
        '--compress=zstd:3',
        '--no-owner',
        '--no-acl',
        '-t',
        docs,
        '-t',
        chunks,
        f'--file={ARCHIVE}/{corpus}.dump',
    )
    source_hash = remote(
        ELM,
        'sudo',
        '-n',
        '-u',
        'postgres',
        'sha256sum',
        f'{ARCHIVE}/{corpus}.dump',
        capture=True,
    ).split()[0]
    LOCAL.mkdir(exist_ok=True)
    run(
        [
            'rsync',
            '-a',
            '--rsync-path=sudo -n -u postgres rsync',
            f'elm:{ARCHIVE}/{corpus}.dump',
            f'{LOCAL}/',
        ]
    )
    run(
        [
            'rsync',
            '-a',
            '-e',
            shlex.join(AWS[:-1]),
            '--rsync-path=sudo -n -u postgres rsync',
            str(LOCAL / f'{corpus}.dump'),
            f'{AWS[-1]}:{DESTINATION}/',
        ]
    )
    target_hash = remote(
        AWS,
        'sudo',
        '-n',
        '-u',
        'postgres',
        'sha256sum',
        f'{DESTINATION}/{corpus}.dump',
        capture=True,
    ).split()[0]
    if source_hash != target_hash:
        raise RuntimeError(f'Archive checksum mismatch: {corpus}')
    remote(
        AWS,
        'sudo',
        '-n',
        '-u',
        'postgres',
        'pg_restore',
        '--exit-on-error',
        '--single-transaction',
        '--no-owner',
        '--no-acl',
        '--dbname=ii_dev',
        f'{DESTINATION}/{corpus}.dump',
    )
    counts = query(
        AWS,
        (
            f"SELECT jsonb_build_object('documents',(SELECT count(*) FROM {docs}),"
            f"'chunks',(SELECT count(*) FROM {chunks}))"
        ),
    )
    if json.loads(counts) != {k: expected[k] for k in ('documents', 'chunks')}:
        raise RuntimeError(f'Restored counts mismatch: {corpus}')
    print(
        json.dumps(
            {
                'event': 'restored_verified',
                'corpus': corpus,
                'sha256': source_hash,
                **json.loads(counts),
            }
        ),
        flush=True,
    )
    remote(
        AWS,
        'sudo',
        '-n',
        '-u',
        'postgres',
        'python3',
        '/tmp/commons_policy_release_build_20260908.py',
        '--corpus',
        corpus,
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('corpora', nargs='+', choices=CORPORA)
    args = parser.parse_args()
    for selected in args.corpora:
        ship(selected)
