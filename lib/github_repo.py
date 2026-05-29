from __future__ import annotations

import asyncio
import base64
import fnmatch
import hashlib
import logging
import os
import time
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Awaitable, Callable, Optional, Sequence
from urllib.parse import quote
from uuid import uuid4

from lib.db import execute_query, query, table_name
from lib.env import GlobalConfig
from lib.oai import get_request_rate_limiter
from lib.sql import build_github_repo_storage_statements
from lib.upstream import (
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
DEFAULT_GITHUB_INCLUDE_GLOBS = ('*.md', '*.markdown', '*.mdx')
DEFAULT_GITHUB_EXCLUDE_GLOBS: tuple[str, ...] = ()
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
    30,
    int(os.getenv('GITHUB_SYNC_INTERVAL_SECONDS', '300')),
)
GITHUB_API_MIN_INTERVAL_SECONDS = max(
    0.0,
    float(os.getenv('GITHUB_API_MIN_INTERVAL_SECONDS', '0.25')),
)
GITHUB_TOO_MANY_REQUESTS_BACKOFF_SECONDS = max(
    1.0,
    float(os.getenv('GITHUB_TOO_MANY_REQUESTS_BACKOFF_SECONDS', '60')),
)
GITHUB_REQUEST_TIMEOUT = (10, 60)
GITHUB_API_RATE_LIMIT_KEY = 'github_api'

_storage_ready = False
_storage_lock = asyncio.Lock()


@dataclass(frozen=True)
class GitHubTreeBlob:
    path: str
    blob_sha: str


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
    owner, sep, repo = normalized.partition('/')
    if not sep or not repo:
        raise ValueError(
            'GitHub repo must be provided as "<owner>/<repo>".'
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


def hash_github_document_content(content: str) -> str:
    return hashlib.sha256(str(content or '').encode('utf-8')).hexdigest()


async def ensure_github_repo_storage() -> None:
    global _storage_ready
    if _storage_ready:
        return

    async with _storage_lock:
        if _storage_ready:
            return

        for statement in build_github_repo_storage_statements(
            repo_table_name=GITHUB_REPO_TABLE,
            document_table_name=GITHUB_DOCUMENT_TABLE,
        ):
            await execute_query(statement, access_mode='primary')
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


class GitHubRepoClient:
    def __init__(
        self,
        *,
        api_base_url: str = GITHUB_API_BASE_URL,
        token: str | None = None,
        request_rate_limiter=None,
    ) -> None:
        self.api_base_url = api_base_url.rstrip('/')
        self.token = str(token or os.getenv('GITHUB_TOKEN') or '').strip()
        self.request_rate_limiter = (
            request_rate_limiter
            or get_request_rate_limiter(
                GITHUB_API_RATE_LIMIT_KEY,
                GITHUB_API_MIN_INTERVAL_SECONDS,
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
            results.append(GitHubTreeBlob(path=path, blob_sha=blob_sha))
        return results

    async def fetch_blob_text(
        self,
        owner: str,
        repo: str,
        blob_sha: str,
    ) -> str:
        payload = await self._request_json(
            f'/repos/{owner}/{repo}/git/blobs/{blob_sha}',
        )
        encoding = str(payload.get('encoding') or '').strip().lower()
        if encoding != 'base64':
            raise ValueError(
                f'Unsupported GitHub blob encoding "{encoding}" '
                f'for {owner}/{repo}:{blob_sha}'
            )
        content = str(payload.get('content') or '')
        normalized = content.replace('\n', '')
        decoded = base64.b64decode(normalized)
        return decoded.decode('utf-8')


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
        source_url: str,
        raw_url: str,
        head_sha: str,
    ) -> None:
        await self.execute_fn(
            f"""
            UPDATE {GITHUB_DOCUMENT_TABLE}
            SET active = TRUE,
                source_url = %s,
                raw_url = %s,
                commit_sha = %s,
                synced_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE repo_id = %s::uuid
              AND path = %s
            """.strip(),
            (source_url, raw_url, head_sha, source_id, path),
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
        await self.execute_fn(
            f"""
            INSERT INTO {GITHUB_DOCUMENT_TABLE} (
                repo_id,
                path,
                title,
                content,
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
                content = EXCLUDED.content,
                content_hash = EXCLUDED.content_hash,
                blob_sha = EXCLUDED.blob_sha,
                source_url = EXCLUDED.source_url,
                raw_url = EXCLUDED.raw_url,
                commit_sha = EXCLUDED.commit_sha,
                active = TRUE,
                synced_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP,
                vector = CASE
                    WHEN {GITHUB_DOCUMENT_TABLE}.content_hash
                         IS DISTINCT FROM EXCLUDED.content_hash
                    THEN NULL
                    ELSE {GITHUB_DOCUMENT_TABLE}.vector
                END
            """.strip(),
            (
                source_id,
                path,
                title,
                content,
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
    ) -> int:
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
        return len(rows)

    async def sync_source(self, source: dict[str, Any]) -> dict[str, int]:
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
            'docs_removed': 0,
        }

        head_sha = await self.client.fetch_branch_head(owner, repo, branch)
        if not GlobalConfig.DRYRUN:
            await self.mark_source_checked(source_id, head_sha)
        if last_synced_head_sha and head_sha == last_synced_head_sha:
            stats['sources_noop'] = 1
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
            seen_paths.append(entry.path)
            current = existing_by_path.get(entry.path)
            source_url, raw_url = build_github_blob_urls(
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
                if not GlobalConfig.DRYRUN:
                    await self.update_document_presence(
                        source_id=source_id,
                        path=entry.path,
                        source_url=source_url,
                        raw_url=raw_url,
                        head_sha=head_sha,
                    )
                continue

            content = await self.client.fetch_blob_text(owner, repo, entry.blob_sha)
            title = derive_github_document_title(entry.path, content)
            content_hash = hash_github_document_content(content)

            if not GlobalConfig.DRYRUN:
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

            if current is None:
                stats['docs_inserted'] += 1
            else:
                stats['docs_updated'] += 1

        if not GlobalConfig.DRYRUN:
            stats['docs_removed'] = await self.deactivate_missing_documents(
                source_id,
                seen_paths,
            )
            await self.mark_source_synced(source_id, head_sha)

        stats['sources_synced'] = 1
        return stats

    async def run_cycle(self) -> Optional[dict[str, Any]]:
        now = self.time_fn()
        if now < self.next_run_at:
            return None

        await self.ensure_storage_fn()
        sources = await self.list_enabled_sources()
        self.next_run_at = self.time_fn() + self.interval_seconds
        if not sources:
            return None

        stats = {
            'sources_checked': 0,
            'sources_synced': 0,
            'sources_noop': 0,
            'docs_seen': 0,
            'docs_inserted': 0,
            'docs_updated': 0,
            'docs_unchanged': 0,
            'docs_removed': 0,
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

        return {
            'dataset': self.dataset_name,
            'stats': stats,
            'operations': operations,
            'active': True,
        }


__all__ = [
    'DEFAULT_GITHUB_EXCLUDE_GLOBS',
    'DEFAULT_GITHUB_INCLUDE_GLOBS',
    'GITHUB_DOCUMENT_TABLE',
    'GITHUB_REPO_TABLE',
    'GITHUB_SYNC_INTERVAL_SECONDS',
    'GitHubRepoClient',
    'GitHubRepoSyncWorker',
    'GitHubTreeBlob',
    'build_github_blob_urls',
    'derive_github_document_title',
    'ensure_github_repo_storage',
    'hash_github_document_content',
    'parse_github_repo_spec',
    'register_github_repo_source',
    'should_track_github_path',
]
