from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import logging
import os
import time
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Awaitable, Callable, Optional, Sequence
from urllib.parse import quote, urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from lib.db import execute_query, index_name, query, table_name
from lib.document import (
    download_cached_markdown,
    normalize_standard_document_id,
    upload_markdown,
)
from lib.embedding import text_encode
from lib.env import GlobalConfig
from lib.github_chunking import (
    GITHUB_CHUNK_POLICY_ID,
    GITHUB_DOCUMENT_CHUNK_MAX_BYTES,
    GITHUB_DOCUMENT_CHUNK_OVERLAP_BLOCKS,
    GITHUB_DOCUMENT_CHUNK_TARGET_BYTES,
    chunk_github_markdown,
)
from lib.llm import refine_query
from lib.oai import get_request_rate_limiter
from lib.reranker import get_rerank_input_limit, rerank
from lib.retrieval import (
    DEFAULT_RESULTS,
    HYBRID_BM25_WEIGHT,
    HYBRID_VECTOR_CONF_FULL_DISTANCE,
    HYBRID_VECTOR_CONF_ZERO_DISTANCE,
    MAX_RESULTS,
    get_public_base_url,
    pack_document_meta,
    topic_query_text,
)
from lib.sql import hybrid_bm25_component_sql, hybrid_vector_component_sql
from lib.upstream import (
    BACKGROUND_PRIORITY,
    UpstreamBusyError,
    delay_upstream_start_slot,
)
from lib.worker_claims import (
    DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    release_worker_claim_safely,
    try_claim_worker_task,
)


logger = logging.getLogger(__name__)

GITHUB_REPO_TABLE = table_name('data_github_repo')
GITHUB_DOCUMENT_TABLE = table_name('data_github_doc')
SYS_CHUNKS_TABLE = table_name('sys_chunks')
GITHUB_CHUNK_BM25_INDEX = index_name('sys_chunks__content__bm25_idx')
DEFAULT_GITHUB_INCLUDE_GLOBS = ('*.md', '*.markdown', '*.mdx', '*.txt')
DEFAULT_GITHUB_EXCLUDE_GLOBS: tuple[str, ...] = ()
GITHUB_DOCUMENT_MAX_BYTES = max(
    1,
    int(os.getenv('GITHUB_DOCUMENT_MAX_BYTES', str(1024 * 1024))),
)
GITHUB_API_BASE_URL = os.getenv(
    'GITHUB_API_BASE_URL',
    'https://api.github.com',
).rstrip('/')
GITHUB_WEB_BASE_URL = os.getenv(
    'GITHUB_WEB_BASE_URL',
    'https://github.com',
).rstrip('/')
GITHUB_RAW_BASE_URL = os.getenv(
    'GITHUB_RAW_BASE_URL',
    'https://raw.githubusercontent.com',
).rstrip('/')
GITHUB_SYNC_INTERVAL_SECONDS = max(
    60,
    int(os.getenv('GITHUB_SYNC_INTERVAL_SECONDS', '1800')),
)
GITHUB_API_MIN_INTERVAL_SECONDS = max(
    0.0,
    float(os.getenv('GITHUB_API_MIN_INTERVAL_SECONDS', '1.0')),
)
GITHUB_TOO_MANY_REQUESTS_BACKOFF_SECONDS = max(
    1.0,
    float(os.getenv('GITHUB_TOO_MANY_REQUESTS_BACKOFF_SECONDS', '60')),
)
GITHUB_REQUEST_TIMEOUT = (10, 60)
GITHUB_API_RATE_LIMIT_KEY = 'github_api'
GITHUB_DEFAULT_SNIPPET_CHARS = 280
GITHUB_CONTENT_PREVIEW_CHARS = 1200
GITHUB_QUERY_EMBED_TIMEOUT_SECONDS = max(
    1.0,
    float(os.getenv('GITHUB_QUERY_EMBED_TIMEOUT_SECONDS', '15')),
)
GITHUB_CHUNK_REPAIR_LIMIT = max(
    1,
    int(os.getenv('GITHUB_CHUNK_REPAIR_LIMIT', '32')),
)
GITHUB_CHUNKS_NOT_READY_MESSAGE = (
    'GitHub documents are synced, but their searchable chunks are not ready '
    'yet. GitHub chunk preparation runs in the background github-sync worker; '
    'please wait for that worker to finish and try again.'
)
_storage_ready = False
_storage_lock = asyncio.Lock()


class GitHubDocumentSkippedError(RuntimeError):
    pass


@dataclass(frozen=True)
class GitHubTreeBlob:
    path: str
    blob_sha: str
    size: int | None = None


@dataclass(frozen=True)
class GitHubChunkPreparationResult:
    prepared: bool
    warnings: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return self.prepared


class QueryConfigurationGitHub(BaseModel):
    refine_query: bool = False
    rerank: bool = False
    repos: list[str] = Field(default_factory=list)
    branch: str | None = None
    snippet_chars: int = GITHUB_DEFAULT_SNIPPET_CHARS
    chunks_per_document: int = 3

    model_config = ConfigDict(extra='forbid')


def _normalize_repo_identifier(value: str, *, label: str) -> str:
    normalized = str(value or '').strip().strip('/')
    if not normalized:
        raise ValueError(f'GitHub {label} must be non-empty.')
    return normalized.lower()


def _normalize_branch(value: str | None) -> str:
    normalized = str(value or 'main').strip()
    if not normalized:
        raise ValueError('GitHub branch must be non-empty.')
    return normalized


def _normalize_globs(
    values: Sequence[str] | None,
    *,
    defaults: Sequence[str],
) -> list[str]:
    normalized = [
        str(value or '').strip()
        for value in (values or defaults)
        if str(value or '').strip()
    ]
    return normalized or list(defaults)


def parse_github_repo_spec(repo_spec: str) -> tuple[str, str]:
    normalized = str(repo_spec or '').strip().strip('/')
    if normalized.startswith('git@github.com:'):
        normalized = normalized.split(':', 1)[1]
    elif normalized.startswith(('http://', 'https://')):
        parsed = urlsplit(normalized)
        if parsed.netloc.lower() != 'github.com':
            raise ValueError('GitHub repo URL must use github.com.')
        normalized = parsed.path.strip('/')
    elif normalized.lower().startswith('github.com/'):
        normalized = normalized.split('/', 1)[1]
    owner, sep, repo = normalized.partition('/')
    repo = repo.split('/', 1)[0].removesuffix('.git')
    if not sep or not repo:
        raise ValueError(
            'GitHub repo must be provided as "<owner>/<repo>" or a GitHub URL.'
        )
    return (
        _normalize_repo_identifier(owner, label='owner'),
        _normalize_repo_identifier(repo, label='repo'),
    )


def build_github_blob_urls(
    owner: str,
    repo: str,
    ref: str,
    path: str,
) -> tuple[str, str]:
    quoted_path = quote(path, safe='/')
    return (
        f'{GITHUB_WEB_BASE_URL}/{owner}/{repo}/blob/{ref}/{quoted_path}',
        f'{GITHUB_RAW_BASE_URL}/{owner}/{repo}/{ref}/{quoted_path}',
    )


def should_track_github_path(
    path: str,
    *,
    include_globs: Sequence[str] | None = None,
    exclude_globs: Sequence[str] | None = None,
) -> bool:
    normalized_path = str(path or '').strip().lstrip('/')
    if not normalized_path:
        return False

    includes = _normalize_globs(
        include_globs,
        defaults=DEFAULT_GITHUB_INCLUDE_GLOBS,
    )
    excludes = _normalize_globs(
        exclude_globs,
        defaults=DEFAULT_GITHUB_EXCLUDE_GLOBS,
    ) if exclude_globs else []

    if not any(fnmatch.fnmatch(normalized_path, pattern) for pattern in includes):
        return False
    if any(fnmatch.fnmatch(normalized_path, pattern) for pattern in excludes):
        return False
    return True


def github_blob_size_allowed(
    blob: GitHubTreeBlob,
    *,
    max_bytes: int = GITHUB_DOCUMENT_MAX_BYTES,
) -> bool:
    if blob.size is None:
        return True
    return 0 <= int(blob.size) <= max_bytes


def is_textual_github_content_type(content_type: str) -> bool:
    normalized = str(content_type or '').split(';', 1)[0].strip().lower()
    if not normalized:
        return True
    if normalized.startswith('text/'):
        return True
    return normalized in {
        'application/octet-stream',
        'application/x-empty',
    }


def derive_github_document_title(path: str, content: str) -> str:
    for raw_line in str(content or '').splitlines():
        line = raw_line.strip()
        if not line.startswith('#'):
            continue
        title = line.lstrip('#').strip()
        if title:
            return title

    stem = PurePosixPath(path or '').stem.replace('_', ' ').replace('-', ' ')
    return stem.strip() or 'Untitled'


def hash_github_document_content(content: str, *, algorithm: str = 'sha1') -> str:
    """Return the Git object hash for markdown content.

    GitHub tree entries already expose this blob object id, so sync uses the
    upstream `blob_sha` directly. This helper is only for validating cached or
    refetched raw content against that version id.
    """
    data = str(content or '').encode('utf-8')
    header = f'blob {len(data)}\0'.encode('utf-8')
    return hashlib.new(algorithm, header + data).hexdigest()


def build_github_chunk_content_hash(content_hash: str) -> str:
    source_hash = str(content_hash or '').strip()
    if not source_hash:
        return ''
    return f'github_chunk:{GITHUB_CHUNK_POLICY_ID}:{source_hash}'


def _github_content_matches_hash(content: str, expected_hash: str) -> bool:
    expected = str(expected_hash or '').strip().lower()
    if not expected:
        return True
    if len(expected) == 40:
        return hash_github_document_content(content, algorithm='sha1') == expected
    if len(expected) == 64:
        return hash_github_document_content(
            content,
            algorithm='sha256',
        ) == expected
    return False


def normalize_github_document_path(path: str) -> str:
    normalized = str(path or '').strip().lstrip('/')
    if not normalized:
        raise ValueError('GitHub document path must be non-empty.')
    if normalized in {'.', '..'}:
        raise ValueError('GitHub document path must be a file path.')
    parts = normalized.split('/')
    if any(part in {'', '.', '..'} for part in parts):
        raise ValueError(f'Invalid GitHub document path: {path}')
    return normalized


def build_github_identifier(
    owner: str,
    repo: str,
    branch: str,
    path: str,
) -> str:
    normalized_path = normalize_github_document_path(path)
    return (
        f'GitHub:{_normalize_repo_identifier(owner, label="owner")}/'
        f'{_normalize_repo_identifier(repo, label="repo")}'
        f'@{_normalize_branch(branch)}:{normalized_path}'
    )


def build_github_standard_document_id(
    owner: str,
    repo: str,
    branch: str,
    path: str,
) -> str:
    normalized_path = normalize_github_document_path(path)
    article_id = (
        f'{_normalize_repo_identifier(owner, label="owner")}/'
        f'{_normalize_repo_identifier(repo, label="repo")}'
        f'@{_normalize_branch(branch)}:{normalized_path}'
    )
    return normalize_standard_document_id('github', article_id)


def _split_github_identifier(identifier: str) -> tuple[str, str, str, str]:
    normalized = str(identifier or '').strip()
    if not normalized:
        raise ValueError('GitHub identifier must be non-empty.')
    if not normalized.lower().startswith('github:'):
        raise ValueError(
            'GitHub identifiers must be github:<owner>/<repo>@<branch>:<path>'
        )
    remainder = normalized[7:]
    repo_ref, separator, path = remainder.partition(':')
    if not separator:
        raise ValueError(
            'GitHub identifiers must be github:<owner>/<repo>@<branch>:<path>'
        )
    repo_spec, branch_separator, branch = repo_ref.partition('@')
    if not branch_separator:
        raise ValueError(
            'GitHub identifiers must be github:<owner>/<repo>@<branch>:<path>'
        )
    owner, repo = parse_github_repo_spec(repo_spec)
    return (
        owner,
        repo,
        _normalize_branch(branch),
        normalize_github_document_path(path),
    )


def _github_content_summary(content: str, *, limit: int) -> str:
    text = ' '.join(str(content or '').split())
    if limit <= 0:
        return text
    return text[:limit]


def pack_github_document_meta(
    row: dict[str, Any],
    *,
    snippet_chars: int = GITHUB_DEFAULT_SNIPPET_CHARS,
) -> dict[str, Any]:
    owner = str(row.get('owner') or '').strip()
    repo = str(row.get('repo') or '').strip()
    branch = str(row.get('branch') or '').strip()
    path = str(row.get('path') or '').strip()
    identifier = build_github_identifier(owner, repo, branch, path)
    base_url = get_public_base_url()
    snippet = _github_content_summary(
        row.get('content_preview') or '',
        limit=max(0, int(snippet_chars)),
    )
    extended = {
        'repo_id': row.get('repo_id') or '',
        'owner': row.get('owner') or '',
        'repo': row.get('repo') or '',
        'branch': row.get('branch') or '',
        'path': row.get('path') or '',
        'blob_sha': row.get('blob_sha') or '',
        'commit_sha': row.get('commit_sha') or '',
        'content_hash': row.get('content_hash') or '',
        'raw_url': row.get('raw_url') or '',
        'active': bool(row.get('active')),
        'synced_at': str(row.get('synced_at') or ''),
        'updated_at': str(row.get('updated_at') or ''),
    }
    matching_chunks = row.get('matching_chunks')
    if matching_chunks:
        extended['matching_chunks'] = matching_chunks
    for key, value in row.items():
        if (
            key.endswith('_score')
            or key.endswith('_distance')
            or key.endswith('_similarity')
        ) and value is not None:
            extended[key] = value
    encoded_identifier = quote(identifier, safe='')
    return pack_document_meta({
        'id': identifier,
        'doi': '',
        'title': row.get('title') or '',
        'abstract': snippet,
        'introduction': '',
        'authors': [],
        'organizations': [owner] if owner else [],
        'categories': ['github', 'markdown'],
        'publish_date': None,
        'journal': 'GitHub',
        'license': '',
        'url': f'{base_url}/documents/{encoded_identifier}',
        'url_source': row.get('source_url') or '',
        'url_markdown': (
            f'{base_url}/api/markdown/plain/{encoded_identifier}'
        ),
    }, extended)


async def ensure_github_repo_storage() -> None:
    global _storage_ready
    if _storage_ready:
        return

    async with _storage_lock:
        if _storage_ready:
            return

        rows = await execute_query(
            """
            SELECT
                to_regclass(%s) AS repo_table,
                to_regclass(%s) AS document_table,
                to_regclass(%s) AS chunks_table
            """.strip(),
            (
                GITHUB_REPO_TABLE,
                GITHUB_DOCUMENT_TABLE,
                SYS_CHUNKS_TABLE,
            ),
            access_mode='read',
        )
        row = rows[0] if rows else {}
        missing = [
            label for label, key in (
                (GITHUB_REPO_TABLE, 'repo_table'),
                (GITHUB_DOCUMENT_TABLE, 'document_table'),
                (SYS_CHUNKS_TABLE, 'chunks_table'),
            )
            if not row.get(key)
        ]
        if missing:
            raise RuntimeError(
                'GitHub storage is not bootstrapped; missing '
                f'{", ".join(missing)}. Run the Commons schema/bootstrap '
                'migration before starting GitHub repo ingestion.'
            )
        _storage_ready = True


async def register_github_repo_source(
    repo_spec: str,
    *,
    branch: str = 'main',
    include_globs: Sequence[str] | None = None,
    exclude_globs: Sequence[str] | None = None,
    enabled: bool = True,
    query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
) -> dict[str, Any]:
    await ensure_github_repo_storage()

    owner, repo = parse_github_repo_spec(repo_spec)
    normalized_branch = _normalize_branch(branch)
    includes = _normalize_globs(
        include_globs,
        defaults=DEFAULT_GITHUB_INCLUDE_GLOBS,
    )
    excludes = _normalize_globs(
        exclude_globs,
        defaults=DEFAULT_GITHUB_EXCLUDE_GLOBS,
    ) if exclude_globs else []

    rows = await query_fn(
        f"""
        INSERT INTO {GITHUB_REPO_TABLE} (
            owner,
            repo,
            branch,
            enabled,
            include_globs,
            exclude_globs
        )
        VALUES (%s, %s, %s, %s, %s::text[], %s::text[])
        ON CONFLICT (owner, repo, branch) DO UPDATE
        SET enabled = EXCLUDED.enabled,
            include_globs = EXCLUDED.include_globs,
            exclude_globs = EXCLUDED.exclude_globs,
            last_synced_head_sha = CASE
                WHEN data_github_repo.include_globs IS DISTINCT FROM EXCLUDED.include_globs
                  OR data_github_repo.exclude_globs IS DISTINCT FROM EXCLUDED.exclude_globs
                THEN NULL
                ELSE data_github_repo.last_synced_head_sha
            END,
            last_synced_at = CASE
                WHEN data_github_repo.include_globs IS DISTINCT FROM EXCLUDED.include_globs
                  OR data_github_repo.exclude_globs IS DISTINCT FROM EXCLUDED.exclude_globs
                THEN NULL
                ELSE data_github_repo.last_synced_at
            END,
            updated_at = CURRENT_TIMESTAMP
        RETURNING
            id::text AS id,
            owner,
            repo,
            branch,
            enabled,
            include_globs,
            exclude_globs
        """.strip(),
        (
            owner,
            repo,
            normalized_branch,
            bool(enabled),
            includes,
            excludes,
        ),
        access_mode='primary',
    )
    return rows[0] if rows else {}


async def register_github_repo_sources(
    sources: Sequence[dict[str, Any]],
    *,
    query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for source in sources:
        rows.append(await register_github_repo_source(
            str(source.get('repo') or source.get('repo_spec') or ''),
            branch=source.get('branch') or 'main',
            include_globs=source.get('include_globs'),
            exclude_globs=source.get('exclude_globs'),
            enabled=bool(source.get('enabled', True)),
            query_fn=query_fn,
        ))
    return rows


async def list_github_repo_sources(
    *,
    include_disabled: bool = True,
    query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
) -> list[dict[str, Any]]:
    await ensure_github_repo_storage()
    where_sql = '' if include_disabled else 'WHERE repo.enabled = TRUE'
    return await query_fn(
        f"""
        SELECT
            repo.id::text AS id,
            repo.owner,
            repo.repo,
            repo.branch,
            repo.enabled,
            repo.include_globs,
            repo.exclude_globs,
            repo.last_seen_head_sha,
            repo.last_synced_head_sha,
            repo.last_checked_at,
            repo.last_synced_at,
            repo.last_error_at,
            repo.last_error_message,
            repo.created_at,
            repo.updated_at,
            COUNT(doc.id)::int AS doc_count,
            COUNT(*) FILTER (WHERE doc.active = TRUE)::int AS active_doc_count
        FROM {GITHUB_REPO_TABLE} AS repo
        LEFT JOIN {GITHUB_DOCUMENT_TABLE} AS doc
          ON doc.repo_id = repo.id
        {where_sql}
        GROUP BY
            repo.id,
            repo.owner,
            repo.repo,
            repo.branch,
            repo.enabled,
            repo.include_globs,
            repo.exclude_globs,
            repo.last_seen_head_sha,
            repo.last_synced_head_sha,
            repo.last_checked_at,
            repo.last_synced_at,
            repo.last_error_at,
            repo.last_error_message,
            repo.created_at,
            repo.updated_at
        ORDER BY repo.updated_at DESC, repo.owner ASC, repo.repo ASC, repo.branch ASC
        """.strip(),
        access_mode='primary',
    )


async def delete_github_repo_sources(
    repos: Sequence[dict[str, Any]],
    *,
    query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
) -> list[dict[str, Any]]:
    await ensure_github_repo_storage()
    deleted: list[dict[str, Any]] = []
    for repo_entry in repos:
        owner, repo = parse_github_repo_spec(
            str(repo_entry.get('repo') or repo_entry.get('repo_spec') or '')
        )
        branch = _normalize_branch(repo_entry.get('branch') or 'main')
        doc_rows = await query_fn(
            f"""
            SELECT path
            FROM {GITHUB_DOCUMENT_TABLE} AS doc
            INNER JOIN {GITHUB_REPO_TABLE} AS repo
              ON repo.id = doc.repo_id
            WHERE repo.owner = %s
              AND repo.repo = %s
              AND repo.branch = %s
            """.strip(),
            (owner, repo, branch),
            access_mode='primary',
        )
        rows = await query_fn(
            f"""
            DELETE FROM {GITHUB_REPO_TABLE}
            WHERE owner = %s
              AND repo = %s
              AND branch = %s
            RETURNING
                id::text AS id,
                owner,
                repo,
                branch
            """.strip(),
            (owner, repo, branch),
            access_mode='primary',
        )
        identifiers = [
            build_github_identifier(owner, repo, branch, str(row.get('path') or ''))
            for row in doc_rows
            if str(row.get('path') or '').strip()
        ]
        if identifiers:
            await execute_query(
                f'DELETE FROM {SYS_CHUNKS_TABLE} WHERE document_id = ANY(%s::text[])',
                (identifiers,),
                access_mode='primary',
            )
        deleted.extend(rows)
    return deleted


async def get_github_document_row_by_identifier(
    identifier: str,
    *,
    include_inactive: bool = False,
    query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
) -> dict[str, Any] | None:
    await ensure_github_repo_storage()
    owner, repo, branch, path = _split_github_identifier(identifier)
    active_sql = '' if include_inactive else 'AND doc.active = TRUE'
    rows = await query_fn(
        f"""
        SELECT
            doc.id::text AS id,
            doc.repo_id::text AS repo_id,
            repo.owner,
            repo.repo,
            repo.branch,
            doc.path,
            doc.title,
            doc.content_preview,
            doc.content_hash,
            doc.blob_sha,
            doc.source_url,
            doc.raw_url,
            doc.commit_sha,
            doc.active,
            doc.synced_at,
            doc.updated_at
        FROM {GITHUB_DOCUMENT_TABLE} AS doc
        INNER JOIN {GITHUB_REPO_TABLE} AS repo
          ON repo.id = doc.repo_id
        WHERE repo.owner = %s
          AND repo.repo = %s
          AND repo.branch = %s
          AND doc.path = %s
          {active_sql}
        LIMIT 1
        """.strip(),
        (owner, repo, branch, path),
        access_mode='read',
    )
    return rows[0] if rows else None


async def get_github_document_meta_by_id(
    identifier: str,
    *,
    query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
) -> dict[str, Any] | None:
    row = await get_github_document_row_by_identifier(
        identifier,
        query_fn=query_fn,
    )
    if row is None:
        return None
    return pack_github_document_meta(row)


async def get_github_markdown_content(
    identifier: str,
    *,
    return_content: bool = False,
    fast: bool = False,
    query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
    client: 'GitHubRepoClient | None' = None,
) -> tuple[str | None, str | None]:
    del fast, return_content
    row = await get_github_document_row_by_identifier(
        identifier,
        query_fn=query_fn,
    )
    if row is None:
        return None, None

    markdown = await get_github_markdown_from_cache_or_source(
        row,
        client=client,
    )
    if markdown is None:
        return None, None
    return None, markdown


async def get_github_markdown_from_cache_or_source(
    row: dict[str, Any],
    *,
    client: 'GitHubRepoClient | None' = None,
) -> str | None:
    standard_id = build_github_standard_document_id(
        str(row.get('owner') or ''),
        str(row.get('repo') or ''),
        str(row.get('branch') or ''),
        str(row.get('path') or ''),
    )
    content_hash = str(row.get('content_hash') or '').strip()

    try:
        cached_content = await download_cached_markdown(standard_id)
    except Exception as exc:
        logger.debug(
            'GitHub markdown cache read failed for %s: %s',
            standard_id,
            exc,
        )
        cached_content = None
    if cached_content is not None:
        if (
            content_hash
            and not _github_content_matches_hash(cached_content, content_hash)
        ):
            logger.warning(
                'Ignoring stale GitHub markdown cache for %s; '
                'content_hash mismatch',
                standard_id,
            )
        else:
            return cached_content

    owner = str(row.get('owner') or '').strip()
    repo = str(row.get('repo') or '').strip()
    commit_sha = str(row.get('commit_sha') or '').strip()
    path = str(row.get('path') or '').strip()
    if not all((owner, repo, commit_sha, path)):
        return None

    try:
        upstream_content = await (client or GitHubRepoClient()).fetch_raw_text(
            owner,
            repo,
            commit_sha,
            path,
        )
    except UpstreamBusyError:
        raise
    except Exception as exc:
        logger.info(
            'GitHub source markdown fetch failed for %s/%s@%s:%s: %s',
            owner,
            repo,
            commit_sha,
            path,
            exc,
        )
        return None

    if upstream_content is None:
        return None
    if content_hash and not _github_content_matches_hash(
        upstream_content,
        content_hash,
    ):
        logger.warning(
            'Ignoring GitHub source markdown for %s; content_hash mismatch',
            standard_id,
        )
        return None

    await _cache_github_markdown_best_effort(
        standard_id,
        upstream_content,
        content_hash=content_hash,
    )
    return upstream_content


async def _cache_github_markdown_best_effort(
    standard_id: str,
    markdown: str,
    *,
    content_hash: str,
) -> str | None:
    if content_hash and not _github_content_matches_hash(markdown, content_hash):
        raise ValueError(
            f'GitHub markdown content_hash mismatch for {standard_id}'
        )
    try:
        cached_doc = await upload_markdown(standard_id, markdown)
        return cached_doc.key
    except Exception as exc:
        logger.debug(
            'GitHub markdown cache write failed for %s: %s',
            standard_id,
            exc,
        )
        return None


async def ensure_github_document_chunks_ready(
    identifier: str,
    *,
    markdown: str | None = None,
    content_hash: str = '',
    dry_run: bool = False,
) -> GitHubChunkPreparationResult:
    row = await get_github_document_row_by_identifier(identifier)
    if row is None:
        raise RuntimeError(f'GitHub document not found: {identifier}')

    expected_hash = (
        str(content_hash or '').strip()
        or str(row.get('content_hash') or '').strip()
    )
    if not expected_hash:
        raise RuntimeError(
            f'GitHub document content_hash missing: {identifier}'
        )
    expected_chunk_hash = build_github_chunk_content_hash(expected_hash)

    readiness = await get_github_document_chunk_readiness(identifier)
    if readiness.get('ready') and not dry_run:
        return GitHubChunkPreparationResult(
            prepared=True,
        )

    from lib.tools import (  # noqa: PLC0415
        prepare_document_chunks_for_markdown,
    )

    if markdown is None:
        markdown = await get_github_markdown_from_cache_or_source(row)
    if not markdown:
        raise RuntimeError(
            f'GitHub markdown unavailable for chunk preparation: {identifier}'
        )
    if not _github_content_matches_hash(markdown, expected_hash):
        raise RuntimeError(
            f'GitHub markdown content_hash mismatch for {identifier}'
        )

    chunk_result = chunk_github_markdown(
        markdown,
        target_bytes=GITHUB_DOCUMENT_CHUNK_TARGET_BYTES,
        max_bytes=GITHUB_DOCUMENT_CHUNK_MAX_BYTES,
        overlap_blocks=GITHUB_DOCUMENT_CHUNK_OVERLAP_BLOCKS,
    )
    if not chunk_result.chunks:
        raise RuntimeError(
            f'GitHub markdown chunking produced no chunks: {identifier}'
        )
    if chunk_result.warnings:
        logger.warning(
            'GitHub chunk warnings for %s policy=%s warnings=%s',
            identifier,
            GITHUB_CHUNK_POLICY_ID,
            list(chunk_result.warnings),
        )

    await prepare_document_chunks_for_markdown(
        identifier,
        markdown,
        content_hash=expected_chunk_hash,
        chunks=chunk_result.chunks,
        atomic_replace=True,
        dry_run=dry_run,
    )
    return GitHubChunkPreparationResult(
        prepared=True,
        warnings=chunk_result.warnings,
    )


async def get_github_document_chunk_readiness(
    identifier: str,
    *,
    query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
) -> dict[str, Any]:
    row = await get_github_document_row_by_identifier(
        identifier,
        query_fn=query_fn,
    )
    if row is None:
        return {
            'exists': False,
            'ready': False,
            'total_count': 0,
            'matching_count': 0,
            'content_hash': '',
        }

    content_hash = str(row.get('content_hash') or '').strip()
    chunk_content_hash = build_github_chunk_content_hash(content_hash)
    rows = await query_fn(
        f"""
        SELECT
            COUNT(*)::int AS total_count,
            COUNT(*) FILTER (
                WHERE content_hash = %s
            )::int AS matching_count
        FROM {SYS_CHUNKS_TABLE}
        WHERE document_id = %s
        """.strip(),
        (chunk_content_hash, identifier),
        access_mode='read',
    )
    stats = rows[0] if rows else {}
    total_count = int(stats.get('total_count') or 0)
    matching_count = int(stats.get('matching_count') or 0)
    return {
        'exists': True,
        'ready': bool(
            chunk_content_hash
            and matching_count > 0
            and total_count == matching_count
        ),
        'total_count': total_count,
        'matching_count': matching_count,
        'content_hash': content_hash,
        'chunk_content_hash': chunk_content_hash,
        'row': row,
    }


def _github_repo_filter_sql(
    *,
    repos: Sequence[str] | None = None,
    branch: str | None = None,
) -> tuple[str, list[Any]]:
    filters = ''
    params: list[Any] = []
    repo_filters: list[str] = []
    for value in repos or []:
        owner, repo = parse_github_repo_spec(str(value or ''))
        repo_filters.append(f'{owner}/{repo}')
    if repo_filters:
        filters += " AND ((repo.owner || '/' || repo.repo) = ANY(%s::text[]))"
        params.append(repo_filters)
    if branch:
        filters += ' AND repo.branch = %s'
        params.append(_normalize_branch(branch))
    return filters, params


def _count_chunk_warnings(result: Any) -> int:
    warnings = getattr(result, 'warnings', ())
    if not warnings:
        return 0
    try:
        return len(warnings)
    except TypeError:
        return 0


async def list_github_documents_needing_chunks(
    *,
    source_id: str | None = None,
    repos: Sequence[str] | None = None,
    branch: str | None = None,
    limit: int = GITHUB_CHUNK_REPAIR_LIMIT,
    query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
) -> list[dict[str, Any]]:
    source_filter = ''
    params: list[Any] = []
    if source_id:
        source_filter = 'AND doc.repo_id = %s::uuid'
        params.append(source_id)
    repo_filter_sql, repo_filter_params = _github_repo_filter_sql(
        repos=repos,
        branch=branch,
    )
    params.extend(repo_filter_params)
    params.extend([GITHUB_CHUNK_POLICY_ID, GITHUB_CHUNK_POLICY_ID])
    params.append(max(1, int(limit)))
    return await query_fn(
        f"""
        SELECT
            doc.id::text AS id,
            doc.repo_id::text AS repo_id,
            repo.owner,
            repo.repo,
            repo.branch,
            doc.path,
            doc.title,
            doc.content_preview,
            doc.content_hash,
            doc.blob_sha,
            doc.source_url,
            doc.raw_url,
            doc.commit_sha,
            doc.active,
            doc.synced_at,
            doc.updated_at,
            (
                'GitHub:' || repo.owner || '/' || repo.repo
                || '@' || repo.branch || ':' || doc.path
            ) AS identifier
        FROM {GITHUB_DOCUMENT_TABLE} AS doc
        INNER JOIN {GITHUB_REPO_TABLE} AS repo
          ON repo.id = doc.repo_id
        WHERE doc.active = TRUE
          AND COALESCE(doc.content_hash, '') <> ''
          {source_filter}
          {repo_filter_sql}
          AND (
              NOT EXISTS (
                  SELECT 1
                  FROM {SYS_CHUNKS_TABLE} AS chunk
                  WHERE chunk.document_id = (
                      'GitHub:' || repo.owner || '/' || repo.repo
                      || '@' || repo.branch || ':' || doc.path
                  )
                    AND chunk.content_hash = (
                        'github_chunk:' || %s::text || ':' || doc.content_hash
                    )
                  LIMIT 1
              )
              OR EXISTS (
                  SELECT 1
                  FROM {SYS_CHUNKS_TABLE} AS chunk
                  WHERE chunk.document_id = (
                      'GitHub:' || repo.owner || '/' || repo.repo
                      || '@' || repo.branch || ':' || doc.path
                  )
                    AND (
                        chunk.content_hash <> (
                            'github_chunk:' || %s::text || ':'
                            || doc.content_hash
                        )
                    )
                  LIMIT 1
              )
          )
        ORDER BY doc.updated_at ASC NULLS FIRST, doc.path ASC
        LIMIT %s
        """.strip(),
        tuple(params),
        access_mode='read',
    )


async def count_github_documents_needing_chunks(
    *,
    repos: Sequence[str] | None = None,
    branch: str | None = None,
    query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
) -> int:
    repo_filter_sql, params = _github_repo_filter_sql(
        repos=repos,
        branch=branch,
    )
    params.extend([GITHUB_CHUNK_POLICY_ID, GITHUB_CHUNK_POLICY_ID])
    rows = await query_fn(
        f"""
        SELECT COUNT(*)::int AS count
        FROM {GITHUB_DOCUMENT_TABLE} AS doc
        INNER JOIN {GITHUB_REPO_TABLE} AS repo
          ON repo.id = doc.repo_id
        WHERE doc.active = TRUE
          AND COALESCE(doc.content_hash, '') <> ''
          {repo_filter_sql}
          AND (
              NOT EXISTS (
                  SELECT 1
                  FROM {SYS_CHUNKS_TABLE} AS chunk
                  WHERE chunk.document_id = (
                      'GitHub:' || repo.owner || '/' || repo.repo
                      || '@' || repo.branch || ':' || doc.path
                  )
                    AND chunk.content_hash = (
                        'github_chunk:' || %s::text || ':' || doc.content_hash
                    )
                  LIMIT 1
              )
              OR EXISTS (
                  SELECT 1
                  FROM {SYS_CHUNKS_TABLE} AS chunk
                  WHERE chunk.document_id = (
                      'GitHub:' || repo.owner || '/' || repo.repo
                      || '@' || repo.branch || ':' || doc.path
                  )
                    AND (
                        chunk.content_hash <> (
                            'github_chunk:' || %s::text || ':'
                            || doc.content_hash
                        )
                    )
                  LIMIT 1
              )
          )
        """.strip(),
        tuple(params),
        access_mode='read',
    )
    return int((rows[0] if rows else {}).get('count') or 0)


async def query_github_documents(
    topic: str,
    max_results: int = DEFAULT_RESULTS,
    config: QueryConfigurationGitHub | None = None,
    *,
    query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = execute_query,
) -> list[dict[str, Any]]:
    await ensure_github_repo_storage()
    cfg = config.model_copy(deep=True) if config else QueryConfigurationGitHub()
    query_text = str(topic or '').strip()
    if not query_text:
        raise ValueError('topic must be non-empty')
    if cfg.refine_query:
        try:
            refined = await refine_query(query_text)
            query_text = topic_query_text(refined)
        except Exception as exc:
            logger.warning('GitHub query refinement failed: %s', exc)

    limit = max(1, min(int(max_results), MAX_RESULTS))
    repo_filters: list[str] = []
    for value in cfg.repos or []:
        owner, repo = parse_github_repo_spec(str(value or ''))
        repo_filters.append(f'{owner}/{repo}')
    branch_filter = _normalize_branch(cfg.branch) if cfg.branch else None
    query_vector = None
    try:
        query_vector = await asyncio.wait_for(
            text_encode(query_text, query=True),
            timeout=GITHUB_QUERY_EMBED_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.info('GitHub query embedding unavailable; using BM25: %s', exc)
    query_vector_value = query_vector

    repo_filter_sql = ''
    repo_filter_params: list[Any] = []
    if repo_filters:
        repo_filter_sql += " AND ((repo.owner || '/' || repo.repo) = ANY(%s::text[]))"
        repo_filter_params.append(repo_filters)
    if branch_filter:
        repo_filter_sql += ' AND repo.branch = %s'
        repo_filter_params.append(branch_filter)

    chunks_per_document = max(1, int(cfg.chunks_per_document))
    chunk_limit = max(
        limit * chunks_per_document,
        limit if not cfg.rerank else get_rerank_input_limit(limit),
    )
    vector_cte = ''
    vector_candidates_cte = ''
    vector_candidate_pool_sql = ''
    vector_order = 'vector_distance'
    vector_component = hybrid_vector_component_sql(
        full_distance=HYBRID_VECTOR_CONF_FULL_DISTANCE,
        zero_distance=HYBRID_VECTOR_CONF_ZERO_DISTANCE,
    )
    bm25_component = hybrid_bm25_component_sql(weight=HYBRID_BM25_WEIGHT)
    if query_vector_value:
        vector_cte = """
        query_vector AS (
            SELECT quantize_to_rabitq8(%s::vector) AS qv
        ),
        """.strip()
        vector_candidates_cte = f"""
        vector_candidates AS (
            SELECT
                ready.chunk_row_id,
                (ready.chunk_vector <-> q.qv)::real AS vector_distance
            FROM ready_chunks AS ready
            CROSS JOIN query_vector AS q
            ORDER BY ready.chunk_vector <-> q.qv
            LIMIT %s
        ),
        """.strip()
        vector_candidate_pool_sql = """
            UNION
            SELECT chunk_row_id FROM vector_candidates
        """.strip()

    sql = f"""
    WITH params AS (
        SELECT %s::text AS bm25_query
    ),
    {vector_cte}
    ready_chunks AS (
        SELECT
            doc.id::text AS id,
            doc.repo_id::text AS repo_id,
            repo.owner,
            repo.repo,
            repo.branch,
            doc.path,
            doc.title,
            doc.content_preview,
            doc.content_hash,
            doc.blob_sha,
            doc.source_url,
            doc.raw_url,
            doc.commit_sha,
            doc.active,
            doc.synced_at,
            doc.updated_at,
            chunk.id AS chunk_row_id,
            chunk.chunk_id,
            chunk.content AS chunk_content,
            chunk.vector AS chunk_vector
        FROM {GITHUB_DOCUMENT_TABLE} AS doc
        INNER JOIN {GITHUB_REPO_TABLE} AS repo
          ON repo.id = doc.repo_id
        INNER JOIN {SYS_CHUNKS_TABLE} AS chunk
          ON chunk.document_id = (
              'GitHub:' || repo.owner || '/' || repo.repo
              || '@' || repo.branch || ':' || doc.path
          )
         AND chunk.content_hash = (
             'github_chunk:' || %s::text || ':' || doc.content_hash
         )
        WHERE doc.active = TRUE
          {repo_filter_sql}
    ),
    {vector_candidates_cte}
    bm25_candidates AS (
        SELECT
            ready.chunk_row_id,
            psql_bm25s_score_query(
                ready.chunk_content,
                '{GITHUB_CHUNK_BM25_INDEX}'::regclass,
                (SELECT bm25_query FROM params),
                TRUE,
                NULL,
                FALSE,
                TRUE
            ) AS bm25_score
        FROM ready_chunks AS ready
        WHERE psql_bm25s_match_query(
            ready.chunk_content,
            '{GITHUB_CHUNK_BM25_INDEX}'::regclass,
            (SELECT bm25_query FROM params),
            TRUE,
            NULL,
            FALSE,
            TRUE
        )
        ORDER BY bm25_score DESC, ready.updated_at DESC, ready.chunk_id ASC
        LIMIT %s
    ),
    candidate_pool AS (
        SELECT chunk_row_id FROM bm25_candidates
        {vector_candidate_pool_sql}
    ),
    pool_max AS (
        SELECT COALESCE(MAX(bm25_score), 0.0::real) AS max_bm25_score
        FROM bm25_candidates
    ),
    score_inputs AS (
        SELECT
            ready.*,
            v.vector_distance,
            GREATEST(
                0.0::double precision,
                1.0::double precision
                    - (
                        (
                            v.vector_distance::double precision
                            * v.vector_distance::double precision
                        ) / 2.0::double precision
                    )
            ) AS vector_sim,
            COALESCE(b.bm25_score, 0.0::real) AS bm25_score,
            CASE
                WHEN max_scores.max_bm25_score > 0.0::real
                    THEN COALESCE(b.bm25_score, 0.0::real)
                        / max_scores.max_bm25_score
                ELSE 0.0::real
            END AS bm25_norm
        FROM candidate_pool AS pool
        INNER JOIN ready_chunks AS ready
          ON ready.chunk_row_id = pool.chunk_row_id
        LEFT JOIN bm25_candidates AS b
          ON b.chunk_row_id = ready.chunk_row_id
        {(
            'LEFT JOIN vector_candidates AS v\n'
            '          ON v.chunk_row_id = ready.chunk_row_id'
        ) if query_vector_value else (
            'LEFT JOIN LATERAL (SELECT NULL::real AS vector_distance) AS v '
            'ON TRUE'
        )}
        CROSS JOIN pool_max AS max_scores
    ),
    scored AS (
        SELECT
            *,
            (
                {vector_component}
                + {bm25_component}
            ) AS hybrid_score
        FROM score_inputs
    )
    SELECT *
    FROM scored
    ORDER BY hybrid_score DESC,
        COALESCE({vector_order}, 1.0e9::real) ASC,
        updated_at DESC,
        chunk_id ASC
    LIMIT %s
    """.strip()
    values: list[Any] = [query_text]
    if query_vector_value:
        values.append(query_vector_value)
    values.append(GITHUB_CHUNK_POLICY_ID)
    values.extend(repo_filter_params)
    if query_vector_value:
        values.append(chunk_limit)
    values.append(chunk_limit)
    values.append(chunk_limit)
    chunk_rows = await query_fn(sql, tuple(values), access_mode='read')

    aggregated: dict[str, dict[str, Any]] = {}
    for chunk_row in chunk_rows:
        identifier = build_github_identifier(
            str(chunk_row.get('owner') or ''),
            str(chunk_row.get('repo') or ''),
            str(chunk_row.get('branch') or ''),
            str(chunk_row.get('path') or ''),
        )
        row = aggregated.get(identifier)
        if row is None:
            row = dict(chunk_row)
            row['matching_chunks'] = []
            aggregated[identifier] = row
        if len(row['matching_chunks']) < chunks_per_document:
            row['matching_chunks'].append(chunk_row.get('chunk_content') or '')
    rows = list(aggregated.values())
    for row in rows:
        if row.get('hybrid_score') is not None:
            row['fusion_score'] = row['hybrid_score']

    if cfg.rerank and len(rows) > 1:
        try:
            scores = await rerank(
                query_text,
                [
                    '\n\n'.join(
                        part for part in (
                            str(row.get('title') or '').strip(),
                            '\n\n'.join(row.get('matching_chunks') or []),
                        ) if part
                    )
                    for row in rows
                ],
            )
            for row, score in zip(rows, scores):
                row['rank_score'] = score
            rows = [
                row
                for row, _ in sorted(
                    zip(rows, scores),
                    key=lambda item: item[1],
                    reverse=True,
                )[:limit]
            ]
        except Exception as exc:
            logger.warning('GitHub query rerank failed: %s', exc)
            for row in rows:
                if row.get('rank_score') is None:
                    row['rank_score'] = row.get('fusion_score')
            rows = rows[:limit]
    else:
        for row in rows:
            if row.get('rank_score') is None:
                row['rank_score'] = row.get('fusion_score')
        rows = rows[:limit]

    return [
        pack_github_document_meta(
            row,
            snippet_chars=cfg.snippet_chars,
        )
        for row in rows
    ]


class GitHubRepoClient:
    def __init__(
        self,
        *,
        api_base_url: str = GITHUB_API_BASE_URL,
        raw_base_url: str = GITHUB_RAW_BASE_URL,
        token: str | None = None,
        request_rate_limiter=None,
        priority: str = BACKGROUND_PRIORITY,
    ) -> None:
        self.api_base_url = api_base_url.rstrip('/')
        self.raw_base_url = raw_base_url.rstrip('/')
        self.token = str(token or os.getenv('GITHUB_TOKEN') or '').strip()
        self.priority = priority
        self.request_rate_limiter = (
            request_rate_limiter
            or get_request_rate_limiter(
                GITHUB_API_RATE_LIMIT_KEY,
                GITHUB_API_MIN_INTERVAL_SECONDS,
                priority=priority,
            )
        )

    def build_headers(self) -> dict[str, str]:
        headers = {
            'Accept': 'application/vnd.github+json',
            'User-Agent': 'II-Commons-GitHub-Worker/1.0',
        }
        if self.token:
            headers['Authorization'] = f'Bearer {self.token}'
        return headers

    async def _request_json(
        self,
        path: str,
        *,
        params: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        response = await self.request_rate_limiter.get(
            f'{self.api_base_url}{path}',
            params=params or {},
            headers=self.build_headers(),
            timeout=GITHUB_REQUEST_TIMEOUT,
        )
        if response.status_code == 429:
            await delay_upstream_start_slot(
                self.request_rate_limiter.key,
                GITHUB_TOO_MANY_REQUESTS_BACKOFF_SECONDS,
                message=f'GitHub API returned 429 for {path}',
            )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError(f'Unexpected GitHub API payload for {path}')
        return payload

    async def fetch_raw_text(
        self,
        owner: str,
        repo: str,
        ref: str,
        path: str,
    ) -> str:
        quoted_path = quote(path, safe='/')
        url = (
            f'{self.raw_base_url}/{owner}/{repo}/'
            f'{quote(ref, safe="")}/{quoted_path}'
        )
        response = await self.request_rate_limiter.get(
            url,
            params={},
            headers=self.build_headers(),
            timeout=GITHUB_REQUEST_TIMEOUT,
        )
        if response.status_code == 429:
            await delay_upstream_start_slot(
                self.request_rate_limiter.key,
                GITHUB_TOO_MANY_REQUESTS_BACKOFF_SECONDS,
                message=f'GitHub raw returned 429 for {owner}/{repo}:{path}',
            )
        response.raise_for_status()
        content_type = response.headers.get('content-type', '')
        if not is_textual_github_content_type(content_type):
            raise GitHubDocumentSkippedError(
                f'non-text GitHub raw content-type: {content_type}'
            )
        try:
            return response.content.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise GitHubDocumentSkippedError(
                'GitHub raw content is not valid UTF-8'
            ) from exc

    async def fetch_branch_head(
        self,
        owner: str,
        repo: str,
        branch: str,
    ) -> str:
        payload = await self._request_json(
            f'/repos/{owner}/{repo}/branches/{quote(branch, safe="")}',
        )
        sha = (
            payload.get('commit') or {}
        ).get('sha')
        normalized = str(sha or '').strip()
        if not normalized:
            raise ValueError(
                f'GitHub branch HEAD missing for {owner}/{repo}@{branch}'
            )
        return normalized

    async def fetch_repo_tree(
        self,
        owner: str,
        repo: str,
        head_sha: str,
    ) -> list[GitHubTreeBlob]:
        payload = await self._request_json(
            f'/repos/{owner}/{repo}/git/trees/{head_sha}',
            params={'recursive': '1'},
        )
        if payload.get('truncated'):
            raise RuntimeError(
                f'GitHub tree listing truncated for {owner}/{repo}@{head_sha}'
            )

        results: list[GitHubTreeBlob] = []
        for node in payload.get('tree') or []:
            if not isinstance(node, dict) or node.get('type') != 'blob':
                continue
            path = str(node.get('path') or '').strip()
            blob_sha = str(node.get('sha') or '').strip()
            if not path or not blob_sha:
                continue
            raw_size = node.get('size')
            size = int(raw_size) if raw_size is not None else None
            results.append(GitHubTreeBlob(
                path=path,
                blob_sha=blob_sha,
                size=size,
            ))
        return results


class GitHubRepoSyncWorker:
    dataset_name = 'github'

    def __init__(
        self,
        *,
        interval_seconds: int = GITHUB_SYNC_INTERVAL_SECONDS,
        query_fn: Callable[..., Awaitable[list[dict[str, Any]]]] = query,
        execute_fn: Callable[..., Awaitable[Any]] = execute_query,
        client: GitHubRepoClient | None = None,
        ensure_storage_fn: Callable[..., Awaitable[None]] = (
            ensure_github_repo_storage
        ),
        claim_fn: Callable[..., Awaitable[bool]] = try_claim_worker_task,
        release_claim_fn: Callable[..., Awaitable[None]] = (
            release_worker_claim_safely
        ),
        prepare_chunks_fn: Callable[..., Awaitable[bool]] = (
            ensure_github_document_chunks_ready
        ),
        time_fn: Callable[[], float] = time.monotonic,
        worker_id: Optional[str] = None,
        lease_seconds: int = DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
    ) -> None:
        self.interval_seconds = max(30, int(interval_seconds))
        self.query_fn = query_fn
        self.execute_fn = execute_fn
        self.client = client or GitHubRepoClient()
        self.ensure_storage_fn = ensure_storage_fn
        self.claim_fn = claim_fn
        self.release_claim_fn = release_claim_fn
        self.prepare_chunks_fn = prepare_chunks_fn
        self.time_fn = time_fn
        self.worker_id = worker_id or str(uuid4())
        self.lease_seconds = int(lease_seconds)
        self.next_run_at = 0.0

    async def list_enabled_sources(self) -> list[dict[str, Any]]:
        return await self.query_fn(
            f"""
            SELECT
                id::text AS id,
                owner,
                repo,
                branch,
                enabled,
                include_globs,
                exclude_globs,
                last_seen_head_sha,
                last_synced_head_sha
            FROM {GITHUB_REPO_TABLE}
            WHERE enabled = TRUE
            ORDER BY updated_at ASC, owner ASC, repo ASC, branch ASC
            """.strip(),
            access_mode='primary',
        )

    async def list_existing_documents(
        self,
        source_id: str,
    ) -> dict[str, dict[str, Any]]:
        rows = await self.query_fn(
            f"""
            SELECT
                id::text AS id,
                path,
                blob_sha,
                content_hash,
                content_preview,
                active
            FROM {GITHUB_DOCUMENT_TABLE}
            WHERE repo_id = %s::uuid
            """.strip(),
            (source_id,),
            access_mode='primary',
        )
        return {
            str(row.get('path') or ''): row
            for row in rows
            if str(row.get('path') or '').strip()
        }

    async def mark_source_checked(
        self,
        source_id: str,
        head_sha: str,
    ) -> None:
        await self.execute_fn(
            f"""
            UPDATE {GITHUB_REPO_TABLE}
            SET last_seen_head_sha = %s,
                last_checked_at = CURRENT_TIMESTAMP,
                last_error_at = NULL,
                last_error_message = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = %s::uuid
            """.strip(),
            (head_sha, source_id),
            access_mode='primary',
        )

    async def mark_source_synced(
        self,
        source_id: str,
        head_sha: str,
    ) -> None:
        await self.execute_fn(
            f"""
            UPDATE {GITHUB_REPO_TABLE}
            SET last_seen_head_sha = %s,
                last_synced_head_sha = %s,
                last_checked_at = CURRENT_TIMESTAMP,
                last_synced_at = CURRENT_TIMESTAMP,
                last_error_at = NULL,
                last_error_message = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = %s::uuid
            """.strip(),
            (head_sha, head_sha, source_id),
            access_mode='primary',
        )

    async def mark_source_error(
        self,
        source_id: str,
        message: str,
    ) -> None:
        await self.execute_fn(
            f"""
            UPDATE {GITHUB_REPO_TABLE}
            SET last_error_at = CURRENT_TIMESTAMP,
                last_error_message = %s,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = %s::uuid
            """.strip(),
            (message[:2000], source_id),
            access_mode='primary',
        )

    async def update_document_presence(
        self,
        *,
        source_id: str,
        path: str,
        blob_sha: str,
        source_url: str,
        raw_url: str,
        head_sha: str,
    ) -> None:
        await self.execute_fn(
            f"""
            UPDATE {GITHUB_DOCUMENT_TABLE}
            SET active = TRUE,
                blob_sha = %s,
                content_hash = %s,
                source_url = %s,
                raw_url = %s,
                commit_sha = %s,
                synced_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE repo_id = %s::uuid
              AND path = %s
            """.strip(),
            (blob_sha, blob_sha, source_url, raw_url, head_sha, source_id, path),
            access_mode='primary',
        )

    async def upsert_document(
        self,
        *,
        source_id: str,
        path: str,
        title: str,
        content: str,
        content_hash: str,
        blob_sha: str,
        source_url: str,
        raw_url: str,
        head_sha: str,
    ) -> None:
        content_preview = _github_content_summary(
            content,
            limit=GITHUB_CONTENT_PREVIEW_CHARS,
        )
        await self.execute_fn(
            f"""
            INSERT INTO {GITHUB_DOCUMENT_TABLE} (
                repo_id,
                path,
                title,
                content_preview,
                content_hash,
                blob_sha,
                source_url,
                raw_url,
                commit_sha,
                active
            )
            VALUES (
                %s::uuid,
                %s,
                %s,
                %s,
                %s,
                %s,
                %s,
                %s,
                %s,
                TRUE
            )
            ON CONFLICT (repo_id, path) DO UPDATE
            SET title = EXCLUDED.title,
                content_preview = EXCLUDED.content_preview,
                content_hash = EXCLUDED.content_hash,
                blob_sha = EXCLUDED.blob_sha,
                source_url = EXCLUDED.source_url,
                raw_url = EXCLUDED.raw_url,
                commit_sha = EXCLUDED.commit_sha,
                active = TRUE,
                synced_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            """.strip(),
            (
                source_id,
                path,
                title,
                content_preview,
                content_hash,
                blob_sha,
                source_url,
                raw_url,
                head_sha,
            ),
            access_mode='primary',
        )

    async def deactivate_missing_documents(
        self,
        source_id: str,
        paths: Sequence[str],
    ) -> list[str]:
        rows = await self.query_fn(
            f"""
            UPDATE {GITHUB_DOCUMENT_TABLE}
            SET active = FALSE,
                updated_at = CURRENT_TIMESTAMP
            WHERE repo_id = %s::uuid
              AND active = TRUE
              AND NOT (path = ANY(%s::text[]))
            RETURNING path
            """.strip(),
            (source_id, list(paths)),
            access_mode='primary',
        )
        return [
            str(row.get('path') or '').strip()
            for row in rows
            if str(row.get('path') or '').strip()
        ]

    async def sync_source(self, source: dict[str, Any]) -> dict[str, int]:
        started_at = time.perf_counter()
        source_id = str(source.get('id') or '').strip()
        owner = str(source.get('owner') or '').strip()
        repo = str(source.get('repo') or '').strip()
        branch = _normalize_branch(source.get('branch'))
        include_globs = source.get('include_globs') or DEFAULT_GITHUB_INCLUDE_GLOBS
        exclude_globs = source.get('exclude_globs') or DEFAULT_GITHUB_EXCLUDE_GLOBS
        last_synced_head_sha = str(source.get('last_synced_head_sha') or '').strip()

        stats = {
            'sources_checked': 1,
            'sources_synced': 0,
            'sources_noop': 0,
            'docs_seen': 0,
            'docs_inserted': 0,
            'docs_updated': 0,
            'docs_unchanged': 0,
            'docs_skipped': 0,
            'docs_removed': 0,
            'chunks_prepared': 0,
            'chunks_repaired': 0,
            'chunks_failed': 0,
            'chunk_warnings': 0,
        }

        head_sha = await self.client.fetch_branch_head(owner, repo, branch)
        if not GlobalConfig.DRYRUN:
            await self.mark_source_checked(source_id, head_sha)
        if last_synced_head_sha and head_sha == last_synced_head_sha:
            if not GlobalConfig.DRYRUN:
                repair_stats = await self.repair_missing_document_chunks(
                    source_id=source_id,
                    owner=owner,
                    repo=repo,
                    branch=branch,
                )
                for key, value in repair_stats.items():
                    stats[key] += int(value)
            if not stats['chunks_repaired'] and not stats['chunks_failed']:
                stats['sources_noop'] = 1
            logger.info(
                'GitHub repo sync source unchanged repo=%s/%s@%s '
                'elapsed=%.3fs stats=%s',
                owner,
                repo,
                branch,
                time.perf_counter() - started_at,
                stats,
            )
            return stats

        tree_entries = await self.client.fetch_repo_tree(owner, repo, head_sha)
        candidate_entries = [
            entry for entry in tree_entries
            if should_track_github_path(
                entry.path,
                include_globs=include_globs,
                exclude_globs=exclude_globs,
            )
        ]
        stats['docs_seen'] = len(candidate_entries)

        existing_by_path = await self.list_existing_documents(source_id)
        seen_paths: list[str] = []

        for entry in candidate_entries:
            if not github_blob_size_allowed(entry):
                stats['docs_skipped'] += 1
                logger.warning(
                    'GitHub document skipped for %s/%s@%s:%s: '
                    'blob size %s exceeds max bytes %s',
                    owner,
                    repo,
                    branch,
                    entry.path,
                    entry.size,
                    GITHUB_DOCUMENT_MAX_BYTES,
                )
                continue

            seen_paths.append(entry.path)
            current = existing_by_path.get(entry.path)
            source_url, raw_url = build_github_blob_urls(
                owner,
                repo,
                head_sha,
                entry.path,
            )
            standard_id = build_github_standard_document_id(
                owner,
                repo,
                branch,
                entry.path,
            )

            if (
                current is not None
                and str(current.get('blob_sha') or '').strip() == entry.blob_sha
            ):
                stats['docs_unchanged'] += 1
                identifier = build_github_identifier(
                    owner,
                    repo,
                    branch,
                    entry.path,
                )
                if not GlobalConfig.DRYRUN:
                    await self.update_document_presence(
                        source_id=source_id,
                        path=entry.path,
                        blob_sha=entry.blob_sha,
                        source_url=source_url,
                        raw_url=raw_url,
                        head_sha=head_sha,
                    )
                    chunk_result = await self.prepare_chunks_fn(identifier)
                    stats['chunk_warnings'] += _count_chunk_warnings(
                        chunk_result,
                    )
                    if chunk_result:
                        stats['chunks_repaired'] += 1
                continue

            try:
                content = await self.client.fetch_raw_text(
                    owner,
                    repo,
                    head_sha,
                    entry.path,
                )
            except GitHubDocumentSkippedError as exc:
                stats['docs_skipped'] += 1
                seen_paths.pop()
                logger.warning(
                    'GitHub document skipped for %s/%s@%s:%s source_url=%s: %s',
                    owner,
                    repo,
                    branch,
                    entry.path,
                    source_url,
                    exc,
                )
                continue
            title = derive_github_document_title(entry.path, content)
            content_hash = entry.blob_sha

            if not GlobalConfig.DRYRUN:
                await _cache_github_markdown_best_effort(
                    standard_id,
                    content,
                    content_hash=content_hash,
                )
                await self.upsert_document(
                    source_id=source_id,
                    path=entry.path,
                    title=title,
                    content=content,
                    content_hash=content_hash,
                    blob_sha=entry.blob_sha,
                    source_url=source_url,
                    raw_url=raw_url,
                    head_sha=head_sha,
                )
                chunk_result = await self.prepare_chunks_fn(
                    build_github_identifier(owner, repo, branch, entry.path),
                    markdown=content,
                    content_hash=content_hash,
                )
                stats['chunk_warnings'] += _count_chunk_warnings(
                    chunk_result,
                )
                if chunk_result:
                    stats['chunks_prepared'] += 1

            if current is None:
                stats['docs_inserted'] += 1
            else:
                stats['docs_updated'] += 1

        if not GlobalConfig.DRYRUN:
            removed_paths = await self.deactivate_missing_documents(
                source_id,
                seen_paths,
            )
            stats['docs_removed'] = len(removed_paths)
            if removed_paths:
                removed_identifiers = [
                    build_github_identifier(owner, repo, branch, path)
                    for path in removed_paths
                ]
                await self.execute_fn(
                    f'DELETE FROM {SYS_CHUNKS_TABLE} '
                    f'WHERE document_id = ANY(%s::text[])',
                    (removed_identifiers,),
                    access_mode='primary',
                )
            await self.mark_source_synced(source_id, head_sha)

        stats['sources_synced'] = 1
        logger.info(
            'GitHub repo sync source done repo=%s/%s@%s elapsed=%.3fs '
            'stats=%s',
            owner,
            repo,
            branch,
            time.perf_counter() - started_at,
            stats,
        )
        return stats

    async def repair_missing_document_chunks(
        self,
        *,
        source_id: str,
        owner: str,
        repo: str,
        branch: str,
    ) -> dict[str, int]:
        stats = {
            'chunks_prepared': 0,
            'chunks_repaired': 0,
            'chunks_failed': 0,
            'chunk_warnings': 0,
        }
        rows = await list_github_documents_needing_chunks(
            source_id=source_id,
            limit=GITHUB_CHUNK_REPAIR_LIMIT,
            query_fn=self.query_fn,
        )
        for row in rows:
            identifier = str(row.get('identifier') or '').strip()
            if not identifier:
                continue
            try:
                chunk_result = await self.prepare_chunks_fn(identifier)
                stats['chunk_warnings'] += _count_chunk_warnings(chunk_result)
                if chunk_result:
                    stats['chunks_repaired'] += 1
            except UpstreamBusyError:
                raise
            except Exception as exc:
                stats['chunks_failed'] += 1
                logger.warning(
                    'GitHub chunk repair failed for %s/%s@%s:%s: %s',
                    owner,
                    repo,
                    branch,
                    row.get('path') or '',
                    exc,
                    exc_info=True,
                )
        return stats

    async def run_cycle(self) -> Optional[dict[str, Any]]:
        cycle_started_at = time.perf_counter()
        now = self.time_fn()
        if now < self.next_run_at:
            return None

        storage_started_at = time.perf_counter()
        await self.ensure_storage_fn()
        sources = await self.list_enabled_sources()
        source_list_elapsed = time.perf_counter() - storage_started_at
        self.next_run_at = self.time_fn() + self.interval_seconds
        if not sources:
            return None
        logger.info(
            'GitHub repo sync cycle start sources=%s source_list_elapsed=%.3fs',
            len(sources),
            source_list_elapsed,
        )

        stats = {
            'sources_checked': 0,
            'sources_synced': 0,
            'sources_noop': 0,
            'docs_seen': 0,
            'docs_inserted': 0,
            'docs_updated': 0,
            'docs_unchanged': 0,
            'docs_skipped': 0,
            'docs_removed': 0,
            'chunks_prepared': 0,
            'chunks_repaired': 0,
            'chunks_failed': 0,
            'chunk_warnings': 0,
            'deferred': 0,
            'errors': 0,
        }
        operations: list[dict[str, Any]] = []

        for source in sources:
            source_id = str(source.get('id') or '').strip()
            owner = str(source.get('owner') or '').strip()
            repo = str(source.get('repo') or '').strip()
            branch = str(source.get('branch') or '').strip()
            claim_key = f'github_repo:{source_id}'
            claimed = False

            if not GlobalConfig.DRYRUN:
                claimed = await self.claim_fn(
                    task_key=claim_key,
                    task_type='github_repo',
                    worker_id=self.worker_id,
                    lease_seconds=self.lease_seconds,
                )
                if not claimed:
                    continue

            try:
                source_stats = await self.sync_source(source)
                for key, value in source_stats.items():
                    stats[key] += int(value)
                operations.append({
                    'action': 'sync_github_repo',
                    'repo': f'{owner}/{repo}',
                    'branch': branch,
                    'stats': source_stats,
                })
            except UpstreamBusyError:
                stats['deferred'] += 1
                if not GlobalConfig.DRYRUN:
                    await self.mark_source_error(
                        source_id,
                        f'upstream busy for {owner}/{repo}@{branch}',
                    )
            except Exception as exc:
                stats['errors'] += 1
                logger.error(
                    'GitHub repo sync failed for %s/%s@%s: %s',
                    owner,
                    repo,
                    branch,
                    exc,
                    exc_info=True,
                )
                if not GlobalConfig.DRYRUN:
                    await self.mark_source_error(source_id, str(exc))
            finally:
                if claimed:
                    await self.release_claim_fn(
                        task_key=claim_key,
                        worker_id=self.worker_id,
                    )

        if not operations and not stats['errors'] and not stats['deferred']:
            return None

        logger.info(
            'GitHub repo sync cycle finished sources=%s operations=%s '
            'elapsed=%.3fs stats=%s',
            len(sources),
            len(operations),
            time.perf_counter() - cycle_started_at,
            stats,
        )
        return {
            'dataset': self.dataset_name,
            'stats': stats,
            'operations': operations,
            'active': True,
        }


__all__ = [
    'QueryConfigurationGitHub',
    'DEFAULT_GITHUB_EXCLUDE_GLOBS',
    'DEFAULT_GITHUB_INCLUDE_GLOBS',
    'GITHUB_DOCUMENT_TABLE',
    'GITHUB_REPO_TABLE',
    'GITHUB_CHUNKS_NOT_READY_MESSAGE',
    'GITHUB_SYNC_INTERVAL_SECONDS',
    'GitHubRepoClient',
    'GitHubRepoSyncWorker',
    'GitHubTreeBlob',
    'build_github_blob_urls',
    'build_github_identifier',
    'build_github_standard_document_id',
    'delete_github_repo_sources',
    'derive_github_document_title',
    'ensure_github_document_chunks_ready',
    'ensure_github_repo_storage',
    'get_github_document_meta_by_id',
    'get_github_document_row_by_identifier',
    'get_github_document_chunk_readiness',
    'get_github_markdown_content',
    'get_github_markdown_from_cache_or_source',
    'hash_github_document_content',
    'count_github_documents_needing_chunks',
    'list_github_documents_needing_chunks',
    'list_github_repo_sources',
    'normalize_github_document_path',
    'parse_github_repo_spec',
    'pack_github_document_meta',
    'query_github_documents',
    'register_github_repo_source',
    'register_github_repo_sources',
    'should_track_github_path',
]
