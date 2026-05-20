#!/usr/bin/env python3
from __future__ import annotations

import argparse
import concurrent.futures
import functools
import hashlib
import json
import os
import sys
import time
from dataclasses import asdict, dataclass
from typing import Iterable, Optional

from botocore.exceptions import ClientError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib.arxiv_html2md import is_arxiv_latexml_error_markdown
from lib.s3 import get_s3_client


DEFAULT_PREFIX = 'arxiv/'
DEFAULT_WORKERS = 24
KNOWN_FATAL_MARKDOWN = (
    'Conversion to HTML had a Fatal error and exited abruptly. '
    'This document may be truncated or damaged.'
)
KNOWN_FATAL_ETAG = hashlib.md5(
    KNOWN_FATAL_MARKDOWN.encode('utf-8'),
    usedforsecurity=False,
).hexdigest()


@dataclass(frozen=True)
class CacheIssue:
    key: str
    size: int
    etag: str
    last_modified: str
    reason: str
    preview: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            'Scan arXiv document-cache markdown objects for cached LaTeXML '
            'fatal error pages.'
        ),
    )
    parser.add_argument(
        '--bucket',
        default=os.getenv('COMMONS_DOCUMENT_CACHE_BUCKET', ''),
        help='S3 bucket name. Defaults to COMMONS_DOCUMENT_CACHE_BUCKET.',
    )
    parser.add_argument(
        '--prefix',
        default=os.getenv('COMMONS_DOCUMENT_CACHE_PREFIX', '').strip('/'),
        help=(
            'Optional cache prefix before arxiv/. Defaults to '
            'COMMONS_DOCUMENT_CACHE_PREFIX.'
        ),
    )
    parser.add_argument(
        '--s3-prefix',
        default='',
        help='Exact S3 key prefix to scan. Overrides --prefix when provided.',
    )
    parser.add_argument(
        '--workers',
        type=int,
        default=DEFAULT_WORKERS,
        help=f'Concurrent S3 object readers. Defaults to {DEFAULT_WORKERS}.',
    )
    parser.add_argument(
        '--mode',
        choices=('full', 'metadata'),
        default='full',
        help=(
            'full downloads object prefixes and detects marker variants; '
            'metadata counts the known 100-byte fatal cache by ETag only.'
        ),
    )
    parser.add_argument(
        '--limit',
        type=int,
        default=0,
        help='Stop after checking this many index.md objects. 0 means full scan.',
    )
    parser.add_argument(
        '--output',
        default='',
        help='Optional JSONL file for bad cache records.',
    )
    parser.add_argument(
        '--delete',
        action='store_true',
        help='Delete confirmed bad cache objects after detection.',
    )
    parser.add_argument(
        '--progress-every',
        type=int,
        default=1000,
        help='Print progress every N checked objects. 0 disables progress.',
    )
    return parser.parse_args()


def arxiv_prefix(prefix: str) -> str:
    normalized = prefix.strip('/')
    return f'{normalized}/arxiv/' if normalized else DEFAULT_PREFIX


def iter_markdown_objects(
    client,
    bucket: str,
    prefix: str,
    limit: int,
) -> Iterable[dict]:
    paginator = client.get_paginator('list_objects_v2')
    seen = 0
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get('Contents', []):
            key = obj.get('Key', '')
            if not key.endswith('/index.md'):
                continue
            yield obj
            seen += 1
            if limit and seen >= limit:
                return


def read_object_text(client, bucket: str, key: str) -> str:
    response = client.get_object(
        Bucket=bucket,
        Key=key,
        Range='bytes=0-4095',
    )
    return response['Body'].read().decode('utf-8', errors='replace')


def check_object(client, bucket: str, obj: dict) -> Optional[CacheIssue]:
    key = obj['Key']
    try:
        text = read_object_text(client, bucket, key)
    except ClientError as exc:
        code = exc.response.get('Error', {}).get('Code', 'ClientError')
        return CacheIssue(
            key=key,
            size=int(obj.get('Size') or 0),
            etag=str(obj.get('ETag') or '').strip('"'),
            last_modified=str(obj.get('LastModified') or ''),
            reason=f's3-read-error:{code}',
            preview='',
        )

    if not is_arxiv_latexml_error_markdown(text):
        return None

    preview = ' '.join(text.split())[:300]
    return CacheIssue(
        key=key,
        size=int(obj.get('Size') or 0),
        etag=str(obj.get('ETag') or '').strip('"'),
        last_modified=str(obj.get('LastModified') or ''),
        reason='latexml-fatal-markdown',
        preview=preview,
    )


def check_object_metadata(obj: dict) -> Optional[CacheIssue]:
    size = int(obj.get('Size') or 0)
    etag = str(obj.get('ETag') or '').strip('"')
    if size != len(KNOWN_FATAL_MARKDOWN.encode('utf-8')):
        return None
    if etag != KNOWN_FATAL_ETAG:
        return None
    return CacheIssue(
        key=obj['Key'],
        size=size,
        etag=etag,
        last_modified=str(obj.get('LastModified') or ''),
        reason='known-latexml-fatal-markdown-etag',
        preview=KNOWN_FATAL_MARKDOWN,
    )


def write_issue(handle, issue: CacheIssue) -> None:
    if handle is None:
        return
    handle.write(json.dumps(asdict(issue), ensure_ascii=False) + '\n')
    handle.flush()


def is_deletable_issue(issue: CacheIssue) -> bool:
    return issue.reason in {
        'latexml-fatal-markdown',
        'known-latexml-fatal-markdown-etag',
    }


def delete_issue_object(client, bucket: str, issue: CacheIssue) -> bool:
    if not is_deletable_issue(issue):
        return False
    try:
        client.delete_object(Bucket=bucket, Key=issue.key)
    except ClientError as exc:
        code = exc.response.get('Error', {}).get('Code', 'ClientError')
        print(
            f'DELETE_FAILED key={issue.key} reason={issue.reason} '
            f'error={code}',
            flush=True,
        )
        return False
    print(
        f'DELETED key={issue.key} reason={issue.reason}',
        flush=True,
    )
    return True


def main() -> int:
    args = parse_args()
    if not args.bucket:
        print(
            'ERROR: --bucket or COMMONS_DOCUMENT_CACHE_BUCKET is required.',
            file=sys.stderr,
        )
        return 2

    prefix = args.s3_prefix.strip('/') + '/' if args.s3_prefix else (
        arxiv_prefix(args.prefix)
    )
    client = get_s3_client()
    started = time.monotonic()
    checked = 0
    bad = 0
    deleted = 0
    output = open(args.output, 'w', encoding='utf-8') if args.output else None

    try:
        if args.mode == 'metadata':
            issues = (
                check_object_metadata(obj)
                for obj in iter_markdown_objects(
                    client,
                    args.bucket,
                    prefix,
                    args.limit,
                )
            )
            for issue in issues:
                checked += 1
                if issue:
                    bad += 1
                    write_issue(output, issue)
                    print(
                        f'BAD key={issue.key} size={issue.size} '
                        f'reason={issue.reason}',
                        flush=True,
                    )
                    if args.delete and delete_issue_object(
                        client,
                        args.bucket,
                        issue,
                    ):
                        deleted += 1
                if args.progress_every and checked % args.progress_every == 0:
                    elapsed = max(time.monotonic() - started, 0.001)
                    print(
                        f'checked={checked} bad={bad} deleted={deleted} '
                        f'rate={checked / elapsed:.1f}/s',
                        flush=True,
                    )
        else:
            checker = functools.partial(check_object, client, args.bucket)
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=max(1, args.workers),
            ) as executor:
                issues = executor.map(
                    checker,
                    iter_markdown_objects(
                        client,
                        args.bucket,
                        prefix,
                        args.limit,
                    ),
                    buffersize=max(1, args.workers * 4),
                )
                for issue in issues:
                    checked += 1
                    if issue:
                        bad += 1
                        write_issue(output, issue)
                        print(
                            f'BAD key={issue.key} size={issue.size} '
                            f'reason={issue.reason}',
                            flush=True,
                        )
                        if args.delete and delete_issue_object(
                            client,
                            args.bucket,
                            issue,
                        ):
                            deleted += 1
                    if (
                        args.progress_every
                        and checked % args.progress_every == 0
                    ):
                        elapsed = max(time.monotonic() - started, 0.001)
                        print(
                            f'checked={checked} bad={bad} '
                            f'deleted={deleted} '
                            f'rate={checked / elapsed:.1f}/s',
                            flush=True,
                        )
    finally:
        if output is not None:
            output.close()

    elapsed = max(time.monotonic() - started, 0.001)
    print(
        json.dumps(
            {
                'bucket': args.bucket,
                'prefix': prefix,
                'checked': checked,
                'bad': bad,
                'deleted': deleted,
                'elapsed_seconds': round(elapsed, 3),
            },
            ensure_ascii=False,
        )
    )
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
