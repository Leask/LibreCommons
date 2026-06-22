import asyncio

from lib.document import document_markdown_key
from lib import github_repo


def test_should_track_github_path_respects_include_and_exclude():
    assert github_repo.should_track_github_path('README.md') is True
    assert github_repo.should_track_github_path('docs/guide.markdown') is True
    assert github_repo.should_track_github_path('docs/page.mdx') is True
    assert github_repo.should_track_github_path('docs/notes.txt') is True
    assert github_repo.should_track_github_path('docs/image.png') is False
    assert github_repo.should_track_github_path(
        'docs/draft.md',
        include_globs=['*.md'],
        exclude_globs=['docs/*'],
    ) is False


def test_github_blob_size_allowed_enforces_max_bytes():
    assert github_repo.github_blob_size_allowed(
        github_repo.GitHubTreeBlob('notes.txt', 'blob', size=None),
        max_bytes=10,
    ) is True
    assert github_repo.github_blob_size_allowed(
        github_repo.GitHubTreeBlob('notes.txt', 'blob', size=10),
        max_bytes=10,
    ) is True
    assert github_repo.github_blob_size_allowed(
        github_repo.GitHubTreeBlob('notes.txt', 'blob', size=11),
        max_bytes=10,
    ) is False


def test_parse_github_repo_spec_accepts_urls():
    assert github_repo.parse_github_repo_spec(
        'https://github.com/Intelligent-Internet/II-Commons-dev',
    ) == ('intelligent-internet', 'ii-commons-dev')
    assert github_repo.parse_github_repo_spec(
        'https://github.com/Intelligent-Internet/II-Commons-dev.git',
    ) == ('intelligent-internet', 'ii-commons-dev')
    assert github_repo.parse_github_repo_spec(
        'https://github.com/Intelligent-Internet/II-Commons-dev/tree/main',
    ) == ('intelligent-internet', 'ii-commons-dev')
    assert github_repo.parse_github_repo_spec(
        'git@github.com:Intelligent-Internet/II-Commons-dev.git',
    ) == ('intelligent-internet', 'ii-commons-dev')


def test_register_github_repo_source_normalizes_inputs(monkeypatch):
    ensure_calls = []
    query_calls = []

    async def fake_ensure():
        ensure_calls.append(True)

    async def fake_query(sql, params=None, **kwargs):
        query_calls.append((sql, params, kwargs))
        return [{
            'id': 'repo-1',
            'owner': 'intelligent-internet',
            'repo': 'ii-commons-dev',
            'branch': 'main',
            'enabled': True,
            'include_globs': ['*.md'],
            'exclude_globs': ['drafts/*'],
        }]

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        fake_ensure,
    )

    row = asyncio.run(
        github_repo.register_github_repo_source(
            'Intelligent-Internet/II-Commons-dev',
            include_globs=['*.md'],
            exclude_globs=['drafts/*'],
            query_fn=fake_query,
        )
    )

    assert row['id'] == 'repo-1'
    assert ensure_calls == [True]
    sql, params, kwargs = query_calls[0]
    assert 'INSERT INTO commons.data_github_repo' in sql
    assert 'ON CONFLICT (owner, repo, branch) DO UPDATE' in sql
    assert 'last_synced_head_sha = CASE' in sql
    assert 'last_synced_at = CASE' in sql
    assert params == (
        'intelligent-internet',
        'ii-commons-dev',
        'main',
        True,
        ['*.md'],
        ['drafts/*'],
    )
    assert kwargs == {'access_mode': 'primary'}


def test_register_github_repo_sources_supports_batch(monkeypatch):
    calls = []

    async def fake_register(repo_spec, **kwargs):
        calls.append((repo_spec, kwargs))
        return {'repo': repo_spec, 'branch': kwargs['branch']}

    monkeypatch.setattr(
        github_repo,
        'register_github_repo_source',
        fake_register,
    )

    rows = asyncio.run(
        github_repo.register_github_repo_sources([
            {'repo': 'ii/docs', 'branch': 'main'},
            {'repo': 'ii/book', 'branch': 'develop', 'enabled': False},
        ])
    )

    assert rows == [
        {'repo': 'ii/docs', 'branch': 'main'},
        {'repo': 'ii/book', 'branch': 'develop'},
    ]
    assert calls[0][0] == 'ii/docs'
    assert calls[1][1]['enabled'] is False


def test_ensure_github_repo_storage_checks_bootstrap_without_ddl(monkeypatch):
    calls = []

    async def fake_execute(sql, params=None, **kwargs):
        calls.append((sql, params, kwargs))
        return [{
            'repo_table': github_repo.GITHUB_REPO_TABLE,
            'document_table': github_repo.GITHUB_DOCUMENT_TABLE,
            'chunks_table': github_repo.SYS_CHUNKS_TABLE,
        }]

    monkeypatch.setattr(github_repo, '_storage_ready', False)
    monkeypatch.setattr(github_repo, 'execute_query', fake_execute)

    asyncio.run(github_repo.ensure_github_repo_storage())

    assert len(calls) == 1
    sql, params, kwargs = calls[0]
    assert 'to_regclass' in sql
    assert 'CREATE TABLE' not in sql
    assert 'CREATE INDEX' not in sql
    assert 'ALTER TABLE' not in sql
    assert params == (
        github_repo.GITHUB_REPO_TABLE,
        github_repo.GITHUB_DOCUMENT_TABLE,
        github_repo.SYS_CHUNKS_TABLE,
    )
    assert kwargs == {'access_mode': 'read'}


def test_build_github_identifier_normalizes_path():
    assert github_repo.build_github_identifier(
        'Intelligent-Internet',
        'II-Commons-dev',
        'main',
        '/docs/README.md',
    ) == 'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md'


def test_build_github_standard_document_id_uses_document_cache_layout():
    standard_id = github_repo.build_github_standard_document_id(
        'II',
        'Docs',
        'main',
        '/README.md',
    )

    assert standard_id == 'github:ii/docs@main:README.md'
    cache_key = document_markdown_key(standard_id)
    assert cache_key.startswith('github/')
    assert cache_key.endswith('/index.md')
    assert '/ii/docs%40main%3AREADME.md/' in cache_key


def test_hash_github_document_content_matches_git_blob_hash():
    assert github_repo.hash_github_document_content('hello\n') == (
        'ce013625030ba8dba906f756967f9e9ca394464a'
    )


def test_github_repo_client_waits_for_rate_slots(monkeypatch):
    calls = []

    def fake_get_request_rate_limiter(key, interval, *, priority):
        calls.append((key, interval, priority))
        return object()

    monkeypatch.setattr(
        github_repo,
        'get_request_rate_limiter',
        fake_get_request_rate_limiter,
    )

    client = github_repo.GitHubRepoClient()

    assert client.request_rate_limiter is not None
    assert calls == [(
        github_repo.GITHUB_API_RATE_LIMIT_KEY,
        github_repo.GITHUB_API_MIN_INTERVAL_SECONDS,
        github_repo.BACKGROUND_PRIORITY,
    )]


def test_get_github_document_meta_by_id_packs_record(monkeypatch):
    async def fake_query(sql, params=None, **kwargs):
        assert 'FROM commons.data_github_doc AS doc' in sql
        assert params == (
            'intelligent-internet',
            'ii-commons-dev',
            'main',
            'docs/README.md',
        )
        return [{
            'id': 'doc-1',
            'repo_id': 'repo-1',
            'owner': 'intelligent-internet',
            'repo': 'ii-commons-dev',
            'branch': 'main',
            'path': 'docs/README.md',
            'title': 'Read Me',
            'content_preview': '# Read Me Body',
            'content_hash': 'hash-1',
            'blob_sha': 'blob-1',
            'source_url': 'https://github.com/intelligent-internet/ii-commons-dev/blob/main/docs/README.md',
            'raw_url': 'https://raw.githubusercontent.com/intelligent-internet/ii-commons-dev/main/docs/README.md',
            'commit_sha': 'commit-1',
            'active': True,
            'synced_at': '2026-01-01T00:00:00+00:00',
            'updated_at': '2026-01-01T00:00:00+00:00',
        }]

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(github_repo, 'get_public_base_url', lambda: 'https://commons.test')

    record = asyncio.run(
        github_repo.get_github_document_meta_by_id(
            'GitHub:Intelligent-Internet/II-Commons-dev@main:docs/README.md',
            query_fn=fake_query,
        )
    )

    assert record['id'] == 'GitHub:intelligent-internet/ii-commons-dev@main:docs/README.md'
    assert record['title'] == 'Read Me'
    assert record['url_source'].startswith('https://github.com/')
    encoded_identifier = (
        'GitHub%3Aintelligent-internet%2Fii-commons-dev%40main%3A'
        'docs%2FREADME.md'
    )
    assert record['url'].endswith(f'/documents/{encoded_identifier}')
    assert record['url_markdown'].endswith(
        f'/api/markdown/plain/{encoded_identifier}'
    )
    assert record['extended']['path'] == 'docs/README.md'


def test_get_github_markdown_content_prefers_consistent_cache(monkeypatch):
    cached_content = '# Cached\nBody'
    cache_reads = []

    async def fake_query(sql, params=None, **kwargs):
        return [{
            'id': 'doc-1',
            'repo_id': 'repo-1',
            'owner': 'intelligent-internet',
            'repo': 'ii-commons-dev',
            'branch': 'main',
            'path': 'docs/README.md',
            'title': 'Read Me',
            'content_preview': '# Cached',
            'content_hash': github_repo.hash_github_document_content(
                cached_content
            ),
            'blob_sha': 'blob-1',
            'source_url': 'https://github.com/intelligent-internet/ii-commons-dev/blob/main/docs/README.md',
            'raw_url': 'https://raw.githubusercontent.com/intelligent-internet/ii-commons-dev/main/docs/README.md',
            'commit_sha': 'commit-1',
            'active': True,
            'synced_at': '2026-01-01T00:00:00+00:00',
            'updated_at': '2026-01-01T00:00:00+00:00',
        }]

    async def fake_download(standard_id):
        cache_reads.append(standard_id)
        return cached_content

    async def fake_upload(*_args, **_kwargs):
        raise AssertionError('cache hit should not upload markdown')

    class FakeClient:
        async def fetch_raw_text(self, *_args):
            raise AssertionError('cache hit should not fetch GitHub raw content')

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(github_repo, 'download_cached_markdown', fake_download)
    monkeypatch.setattr(github_repo, 'upload_markdown', fake_upload)

    _, markdown = asyncio.run(
        github_repo.get_github_markdown_content(
            'GitHub:Intelligent-Internet/II-Commons-dev@main:docs/README.md',
            return_content=True,
            query_fn=fake_query,
            client=FakeClient(),
        )
    )

    assert markdown == cached_content
    assert cache_reads == [
        'github:intelligent-internet/ii-commons-dev@main:docs/README.md'
    ]


def test_get_github_markdown_content_fetches_source_on_cache_miss(monkeypatch):
    source_content = '# Source\nBody'
    uploads = []
    fetches = []

    async def fake_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        return [{
            'id': 'doc-1',
            'repo_id': 'repo-1',
            'owner': 'intelligent-internet',
            'repo': 'ii-commons-dev',
            'branch': 'main',
            'path': 'docs/README.md',
            'title': 'Read Me',
            'content_preview': '# Source',
            'content_hash': github_repo.hash_github_document_content(
                source_content
            ),
            'blob_sha': 'blob-1',
            'source_url': 'https://github.com/intelligent-internet/ii-commons-dev/blob/commit-1/docs/README.md',
            'raw_url': 'https://raw.githubusercontent.com/intelligent-internet/ii-commons-dev/commit-1/docs/README.md',
            'commit_sha': 'commit-1',
            'active': True,
            'synced_at': '2026-01-01T00:00:00+00:00',
            'updated_at': '2026-01-01T00:00:00+00:00',
        }]

    async def fake_download(_standard_id):
        return None

    async def fake_upload(standard_id, markdown):
        uploads.append((standard_id, markdown))
        return type('Cached', (), {'key': 'github/cache/key/index.md'})()

    class FakeClient:
        async def fetch_raw_text(self, owner, repo, ref, path):
            fetches.append((owner, repo, ref, path))
            return source_content

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(github_repo, 'download_cached_markdown', fake_download)
    monkeypatch.setattr(github_repo, 'upload_markdown', fake_upload)

    _, markdown = asyncio.run(
        github_repo.get_github_markdown_content(
            'GitHub:Intelligent-Internet/II-Commons-dev@main:docs/README.md',
            query_fn=fake_query,
            client=FakeClient(),
        )
    )

    assert markdown == source_content
    assert fetches == [(
        'intelligent-internet',
        'ii-commons-dev',
        'commit-1',
        'docs/README.md',
    )]
    assert uploads == [(
        'github:intelligent-internet/ii-commons-dev@main:docs/README.md',
        source_content,
    )]


def test_get_github_markdown_content_does_not_fallback_to_db_content(
    monkeypatch,
):
    async def fake_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        return [{
            'id': 'doc-1',
            'repo_id': 'repo-1',
            'owner': 'intelligent-internet',
            'repo': 'ii-commons-dev',
            'branch': 'main',
            'path': 'docs/README.md',
            'title': 'Read Me',
            'content': '# Legacy DB content',
            'content_preview': '# Preview',
            'content_hash': 'hash-1',
            'blob_sha': 'blob-1',
            'source_url': 'https://github.com/intelligent-internet/ii-commons-dev/blob/main/docs/README.md',
            'raw_url': 'https://raw.githubusercontent.com/intelligent-internet/ii-commons-dev/main/docs/README.md',
            'commit_sha': 'commit-1',
            'active': True,
            'synced_at': '2026-01-01T00:00:00+00:00',
            'updated_at': '2026-01-01T00:00:00+00:00',
        }]

    async def fake_download(_standard_id):
        return None

    class FailingClient:
        async def fetch_raw_text(self, *_args):
            raise RuntimeError('upstream unavailable')

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(github_repo, 'download_cached_markdown', fake_download)

    _, markdown = asyncio.run(
        github_repo.get_github_markdown_content(
            'GitHub:Intelligent-Internet/II-Commons-dev@main:docs/README.md',
            query_fn=fake_query,
            client=FailingClient(),
        )
    )

    assert markdown is None


def test_github_chunk_readiness_rejects_stale_mixed_chunks(monkeypatch):
    async def fake_query(sql, params=None, **kwargs):
        del kwargs
        if f'FROM {github_repo.GITHUB_DOCUMENT_TABLE}' in sql:
            return [{
                'owner': 'ii',
                'repo': 'docs',
                'branch': 'main',
                'path': 'guide.md',
                'content_hash': 'hash-current',
            }]
        if f'FROM {github_repo.SYS_CHUNKS_TABLE}' in sql:
            assert params == (
                github_repo.build_github_chunk_content_hash('hash-current'),
                'GitHub:ii/docs@main:guide.md',
            )
            return [{
                'total_count': 3,
                'matching_count': 2,
            }]
        raise AssertionError(sql)

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        lambda: asyncio.sleep(0),
    )

    readiness = asyncio.run(
        github_repo.get_github_document_chunk_readiness(
            'GitHub:ii/docs@main:guide.md',
            query_fn=fake_query,
        )
    )

    assert readiness['exists'] is True
    assert readiness['ready'] is False
    assert readiness['total_count'] == 3
    assert readiness['matching_count'] == 2


def test_ensure_github_chunks_uses_atomic_replace(monkeypatch):
    captured = {}

    async def fake_get_row(_identifier):
        return {
            'content_hash': github_repo.hash_github_document_content(
                '# Guide\n'
            ),
        }

    async def fake_readiness(_identifier):
        return {
            'ready': False,
            'total_count': 0,
            'matching_count': 0,
        }

    async def fake_prepare(
        identifier,
        markdown,
        *,
        content_hash='',
        chunks=None,
        atomic_replace=False,
        dry_run=False,
    ):
        captured.update({
            'identifier': identifier,
            'markdown': markdown,
            'content_hash': content_hash,
            'chunks': chunks,
            'atomic_replace': atomic_replace,
            'dry_run': dry_run,
        })
        return True

    monkeypatch.setattr(
        github_repo,
        'get_github_document_row_by_identifier',
        fake_get_row,
    )
    monkeypatch.setattr(
        github_repo,
        'get_github_document_chunk_readiness',
        fake_readiness,
    )
    monkeypatch.setattr(
        'lib.tools.prepare_document_chunks_for_markdown',
        fake_prepare,
    )

    result = asyncio.run(
        github_repo.ensure_github_document_chunks_ready(
            'GitHub:ii/docs@main:guide.md',
            markdown='# Guide\n',
        )
    )

    assert bool(result) is True
    assert captured['identifier'] == 'GitHub:ii/docs@main:guide.md'
    assert captured['atomic_replace'] is True
    assert captured['chunks'] == ['# Guide']
    source_hash = github_repo.hash_github_document_content(
        '# Guide\n'
    )
    assert captured['content_hash'] == (
        github_repo.build_github_chunk_content_hash(source_hash)
    )


def test_list_github_documents_needing_chunks_includes_stale_chunks():
    captured = {}

    async def fake_query(sql, params=None, **kwargs):
        captured['sql'] = sql
        captured['params'] = params
        captured['kwargs'] = kwargs
        return []

    asyncio.run(
        github_repo.list_github_documents_needing_chunks(
            limit=5,
            query_fn=fake_query,
        )
    )

    assert captured['kwargs'] == {'access_mode': 'read'}
    assert 'NOT EXISTS' in captured['sql']
    assert "'github_chunk:' || %s::text || ':'" in captured['sql']
    assert 'chunk.chunk_policy_id' not in captured['sql']
    assert captured['params'] == (
        github_repo.GITHUB_CHUNK_POLICY_ID,
        github_repo.GITHUB_CHUNK_POLICY_ID,
        5,
    )


def test_delete_github_repo_sources_deletes_each_repo(monkeypatch):
    query_calls = []
    execute_calls = []

    async def fake_query(sql, params=None, **kwargs):
        query_calls.append((sql, params, kwargs))
        if sql.startswith('SELECT path'):
            return [{'path': 'docs/README.md'}]
        return [{
            'id': 'repo-1',
            'owner': params[0],
            'repo': params[1],
            'branch': params[2],
        }]

    async def fake_execute(sql, params=None, **kwargs):
        execute_calls.append((sql, params, kwargs))
        return []

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(
        github_repo,
        'execute_query',
        fake_execute,
    )

    deleted = asyncio.run(
        github_repo.delete_github_repo_sources(
            [
                {'repo': 'ii/docs', 'branch': 'main'},
                {'repo': 'ii/book', 'branch': 'dev'},
            ],
            query_fn=fake_query,
        )
    )

    assert [row['repo'] for row in deleted] == ['docs', 'book']
    assert len(query_calls) == 4
    assert 'SELECT path' in query_calls[0][0]
    assert 'DELETE FROM commons.data_github_repo' in query_calls[1][0]
    assert execute_calls == [(
        'DELETE FROM commons.sys_chunks WHERE document_id = ANY(%s::text[])',
        (['GitHub:ii/docs@main:docs/README.md'],),
        {'access_mode': 'primary'},
    ), (
        'DELETE FROM commons.sys_chunks WHERE document_id = ANY(%s::text[])',
        (['GitHub:ii/book@dev:docs/README.md'],),
        {'access_mode': 'primary'},
    )]


def test_list_github_repo_sources_groups_all_selected_repo_columns(monkeypatch):
    captured = {}

    async def fake_query(sql, params=None, **kwargs):
        captured['sql'] = sql
        captured['params'] = params
        captured['kwargs'] = kwargs
        return []

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        lambda: asyncio.sleep(0),
    )

    rows = asyncio.run(
        github_repo.list_github_repo_sources(query_fn=fake_query)
    )

    assert rows == []
    sql = captured['sql']
    assert 'GROUP BY' in sql
    assert 'repo.owner' in sql
    assert 'repo.repo' in sql
    assert 'repo.branch' in sql
    assert captured['kwargs'] == {'access_mode': 'primary'}


def test_query_github_documents_searches_chunks_not_file_vectors(monkeypatch):
    captured = {}

    async def fake_query(sql, params=None, **kwargs):
        captured['sql'] = sql
        captured['params'] = params
        captured['kwargs'] = kwargs
        assert f'FROM {github_repo.GITHUB_DOCUMENT_TABLE} AS doc' in sql
        assert f'INNER JOIN {github_repo.SYS_CHUNKS_TABLE} AS chunk' in sql
        assert 'vector_candidates AS' in sql
        assert 'ORDER BY ready.chunk_vector <-> q.qv' in sql
        assert 'psql_bm25s_score_query' in sql
        assert 'psql_bm25s_match_query' in sql
        assert github_repo.GITHUB_CHUNK_BM25_INDEX in sql
        assert 'bm25_norm' in sql
        assert 'websearch_to_tsquery' not in sql
        assert 'to_tsvector' not in sql
        assert 'ts_rank_cd' not in sql
        assert 'chunk.vector IS NOT NULL' not in sql
        assert 'doc.vector' not in sql
        return [{
            'id': 'doc-1',
            'repo_id': 'repo-1',
            'owner': 'ii',
            'repo': 'docs',
            'branch': 'main',
            'path': 'guide.md',
            'title': 'Guide',
            'content_preview': 'Guide preview',
            'content_hash': 'hash-1',
            'blob_sha': 'blob-1',
            'source_url': 'https://github.com/ii/docs/blob/main/guide.md',
            'raw_url': 'https://raw.githubusercontent.com/ii/docs/main/guide.md',
            'commit_sha': 'commit-1',
            'active': True,
            'synced_at': None,
            'updated_at': None,
            'chunk_id': 0,
            'chunk_content': 'runtime chunk',
            'vector_distance': 0.1,
            'bm25_score': 1.0,
            'hybrid_score': 1.0,
        }]

    async def fake_text_encode(_value, query=False):
        assert query is True
        return [0.1, 0.2, 0.3]

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(github_repo, 'text_encode', fake_text_encode)

    rows = asyncio.run(
        github_repo.query_github_documents(
            'gpu runtime setup',
            config=github_repo.QueryConfigurationGitHub(),
            query_fn=fake_query,
        )
    )

    assert rows[0]['extended']['matching_chunks'] == ['runtime chunk']
    assert rows[0]['extended']['hybrid_score'] == 1.0
    assert rows[0]['extended']['fusion_score'] == 1.0
    assert rows[0]['extended']['rank_score'] == 1.0
    assert rows[0]['extended']['bm25_score'] == 1.0
    assert rows[0]['extended']['vector_distance'] == 0.1
    params = captured['params']
    assert params is not None
    assert params[0] == 'gpu runtime setup'
    assert params[1] == [0.1, 0.2, 0.3]
    assert params[2] == github_repo.GITHUB_CHUNK_POLICY_ID


def test_query_github_documents_adds_matching_chunks_without_cold_prepare(
    monkeypatch,
):
    async def fake_query(sql, params=None, **kwargs):
        assert kwargs == {'access_mode': 'read'}
        assert 'WITH chunk_state AS' not in sql
        assert 'metadata_rank DESC' not in sql
        return [{
            'id': 'doc-1',
            'repo_id': 'repo-1',
            'owner': 'ii',
            'repo': 'docs',
            'branch': 'main',
            'path': 'guide.md',
            'title': 'Guide',
            'content_preview': 'Guide preview',
            'content_hash': 'hash-1',
            'blob_sha': 'blob-1',
            'source_url': 'https://github.com/ii/docs/blob/main/guide.md',
            'raw_url': 'https://raw.githubusercontent.com/ii/docs/main/guide.md',
            'commit_sha': 'commit-1',
            'active': True,
            'synced_at': None,
            'updated_at': None,
            'chunk_id': 0,
            'chunk_content': 'runtime chunk',
            'vector_distance': None,
            'bm25_score': 1.0,
            'hybrid_score': 1.0,
        }]

    async def fake_text_encode(_value, query=False):
        assert query is True
        return None

    async def fail_get_chunks_ready(*_args, **_kwargs):
        raise AssertionError('GitHub query must not prepare chunks')

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(github_repo, 'text_encode', fake_text_encode)
    monkeypatch.setattr('lib.tools.get_chunks_ready', fail_get_chunks_ready)

    rows = asyncio.run(
        github_repo.query_github_documents(
            'runtime setup',
            max_results=3,
            query_fn=fake_query,
        )
    )

    assert rows[0]['extended']['matching_chunks'] == ['runtime chunk']
    assert rows[0]['extended']['hybrid_score'] == 1.0
    assert rows[0]['extended']['fusion_score'] == 1.0
    assert rows[0]['extended']['rank_score'] == 1.0
    assert rows[0]['extended']['bm25_score'] == 1.0
    assert 'vector_distance' not in rows[0]['extended']


def test_query_github_documents_falls_back_to_fusion_score_when_rerank_fails(
    monkeypatch,
):
    async def fake_query(sql, params=None, **kwargs):
        del sql, params
        assert kwargs == {'access_mode': 'read'}
        return [
            {
                'id': 'doc-1',
                'repo_id': 'repo-1',
                'owner': 'ii',
                'repo': 'docs',
                'branch': 'main',
                'path': 'guide.md',
                'title': 'Guide',
                'content_preview': 'Guide preview',
                'content_hash': 'hash-1',
                'blob_sha': 'blob-1',
                'source_url': 'https://github.com/ii/docs/blob/main/guide.md',
                'raw_url': (
                    'https://raw.githubusercontent.com/ii/docs/main/guide.md'
                ),
                'commit_sha': 'commit-1',
                'active': True,
                'synced_at': None,
                'updated_at': None,
                'chunk_id': 0,
                'chunk_content': 'guide chunk',
                'vector_distance': None,
                'bm25_score': 1.0,
                'hybrid_score': 1.0,
            },
            {
                'id': 'doc-2',
                'repo_id': 'repo-1',
                'owner': 'ii',
                'repo': 'docs',
                'branch': 'main',
                'path': 'notes.md',
                'title': 'Notes',
                'content_preview': 'Notes preview',
                'content_hash': 'hash-2',
                'blob_sha': 'blob-2',
                'source_url': 'https://github.com/ii/docs/blob/main/notes.md',
                'raw_url': (
                    'https://raw.githubusercontent.com/ii/docs/main/notes.md'
                ),
                'commit_sha': 'commit-2',
                'active': True,
                'synced_at': None,
                'updated_at': None,
                'chunk_id': 0,
                'chunk_content': 'notes chunk',
                'vector_distance': None,
                'bm25_score': 0.5,
                'hybrid_score': 0.5,
            },
        ]

    async def fake_text_encode(_value, query=False):
        assert query is True
        return None

    async def fake_rerank(*_args, **_kwargs):
        raise RuntimeError('rerank unavailable')

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(github_repo, 'text_encode', fake_text_encode)
    monkeypatch.setattr(github_repo, 'rerank', fake_rerank)

    rows = asyncio.run(
        github_repo.query_github_documents(
            'guide',
            max_results=2,
            config=github_repo.QueryConfigurationGitHub(rerank=True),
            query_fn=fake_query,
        )
    )

    assert rows[0]['extended']['fusion_score'] == 1.0
    assert rows[0]['extended']['rank_score'] == 1.0
    assert rows[1]['extended']['fusion_score'] == 0.5
    assert rows[1]['extended']['rank_score'] == 0.5


def test_query_github_documents_searches_ready_chunk_content_beyond_preview(
    monkeypatch,
):
    long_chunk = (
        ('front matter ' * 20)
        + 'needle beyond preview'
        + (' trailing context' * 20)
    )

    async def fake_query(sql, params=None, **kwargs):
        assert kwargs == {'access_mode': 'read'}
        assert 'COALESCE(doc.content_preview' not in sql
        assert 'ready.chunk_content' in sql
        assert params == (
            'needle beyond preview',
            github_repo.GITHUB_CHUNK_POLICY_ID,
            9,
            9,
        )
        return [{
            'id': 'doc-1',
            'repo_id': 'repo-1',
            'owner': 'ii',
            'repo': 'docs',
            'branch': 'main',
            'path': 'guide.md',
            'title': 'Guide',
            'content_preview': 'Guide preview',
            'content_hash': 'hash-1',
            'blob_sha': 'blob-1',
            'source_url': 'https://github.com/ii/docs/blob/main/guide.md',
            'raw_url': 'https://raw.githubusercontent.com/ii/docs/main/guide.md',
            'commit_sha': 'commit-1',
            'active': True,
            'synced_at': None,
            'updated_at': None,
            'chunk_id': 0,
            'chunk_content': long_chunk,
            'vector_distance': None,
            'bm25_score': 1.0,
            'hybrid_score': 1.0,
        }]

    async def fake_text_encode(_value, query=False):
        assert query is True
        return None

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(github_repo, 'text_encode', fake_text_encode)

    rows = asyncio.run(
        github_repo.query_github_documents(
            'needle beyond preview',
            max_results=3,
            query_fn=fake_query,
        )
    )

    assert rows[0]['extended']['matching_chunks'] == [long_chunk]


def test_query_github_documents_uses_refined_topic_items(monkeypatch):
    async def fake_query(sql, params=None, **kwargs):
        assert kwargs == {'access_mode': 'read'}
        assert params[0] == 'gpu runtime, cuda setup'
        return []

    async def fake_text_encode(value, query=False):
        assert value == 'gpu runtime, cuda setup'
        assert query is True
        return None

    async def fake_refine_query(value):
        assert value == 'gpu setup'
        return ['gpu runtime', 'cuda setup']

    monkeypatch.setattr(
        github_repo,
        'ensure_github_repo_storage',
        lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(github_repo, 'text_encode', fake_text_encode)
    monkeypatch.setattr(github_repo, 'refine_query', fake_refine_query)

    rows = asyncio.run(
        github_repo.query_github_documents(
            'gpu setup',
            config=github_repo.QueryConfigurationGitHub(refine_query=True),
            query_fn=fake_query,
        )
    )

    assert rows == []


def test_github_sync_worker_noops_when_head_unchanged(monkeypatch):
    query_calls = []
    execute_calls = []
    claim_calls = []
    release_calls = []

    class FakeClient:
        async def fetch_branch_head(self, owner, repo, branch):
            assert (owner, repo, branch) == (
                'ii',
                'docs',
                'main',
            )
            return 'head-1'

    async def fake_query(sql, params=None, **kwargs):
        query_calls.append((sql, params, kwargs))
        if f'FROM {github_repo.GITHUB_REPO_TABLE}' in sql:
            return [{
                'id': 'repo-1',
                'owner': 'ii',
                'repo': 'docs',
                'branch': 'main',
                'enabled': True,
                'include_globs': ['*.md'],
                'exclude_globs': [],
                'last_seen_head_sha': 'head-1',
                'last_synced_head_sha': 'head-1',
            }]
        if f'FROM {github_repo.GITHUB_DOCUMENT_TABLE}' in sql:
            return []
        raise AssertionError(sql)

    async def fake_execute(sql, params=None, **kwargs):
        execute_calls.append((sql, params, kwargs))
        return []

    async def fake_claim(**kwargs):
        claim_calls.append(kwargs)
        return True

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    monkeypatch.setattr('lib.github_repo.GlobalConfig.DRYRUN', False)

    worker = github_repo.GitHubRepoSyncWorker(
        interval_seconds=300,
        query_fn=fake_query,
        execute_fn=fake_execute,
        client=FakeClient(),
        ensure_storage_fn=lambda: asyncio.sleep(0),
        claim_fn=fake_claim,
        release_claim_fn=fake_release,
        worker_id='00000000-0000-0000-0000-000000000010',
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'github',
        'stats': {
            'sources_checked': 1,
            'sources_synced': 0,
            'sources_noop': 1,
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
        },
        'operations': [{
            'action': 'sync_github_repo',
            'repo': 'ii/docs',
            'branch': 'main',
            'stats': {
                'sources_checked': 1,
                'sources_synced': 0,
                'sources_noop': 1,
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
            },
        }],
        'active': True,
    }
    assert len(execute_calls) == 1
    sql, params, kwargs = execute_calls[0]
    assert f'UPDATE {github_repo.GITHUB_REPO_TABLE}' in sql
    assert 'SET last_seen_head_sha = %s' in sql
    assert 'last_error_at = NULL' in sql
    assert 'last_error_message = NULL' in sql
    assert params == ('head-1', 'repo-1')
    assert kwargs == {'access_mode': 'primary'}
    assert claim_calls == [{
        'task_key': 'github_repo:repo-1',
        'task_type': 'github_repo',
        'worker_id': '00000000-0000-0000-0000-000000000010',
        'lease_seconds': worker.lease_seconds,
    }]
    assert release_calls == [{
        'task_key': 'github_repo:repo-1',
        'worker_id': '00000000-0000-0000-0000-000000000010',
    }]


def test_github_sync_worker_repairs_missing_chunks_when_head_unchanged(
    monkeypatch,
):
    prepared_chunks = []

    class FakeClient:
        async def fetch_branch_head(self, owner, repo, branch):
            assert (owner, repo, branch) == ('ii', 'docs', 'main')
            return 'head-1'

    async def fake_query(sql, params=None, **kwargs):
        if f'FROM {github_repo.GITHUB_REPO_TABLE}' in sql:
            return [{
                'id': 'repo-1',
                'owner': 'ii',
                'repo': 'docs',
                'branch': 'main',
                'enabled': True,
                'include_globs': ['*.md'],
                'exclude_globs': [],
                'last_seen_head_sha': 'head-1',
                'last_synced_head_sha': 'head-1',
            }]
        if f'FROM {github_repo.GITHUB_DOCUMENT_TABLE}' in sql:
            assert 'NOT EXISTS' in sql
            assert params == (
                'repo-1',
                github_repo.GITHUB_CHUNK_POLICY_ID,
                github_repo.GITHUB_CHUNK_POLICY_ID,
                github_repo.GITHUB_CHUNK_REPAIR_LIMIT,
            )
            return [{
                'id': 'doc-1',
                'repo_id': 'repo-1',
                'owner': 'ii',
                'repo': 'docs',
                'branch': 'main',
                'path': 'guide.md',
                'content_hash': 'hash-1',
                'identifier': 'GitHub:ii/docs@main:guide.md',
            }]
        raise AssertionError(sql)

    async def fake_execute(_sql, _params=None, **_kwargs):
        return []

    async def fake_prepare_chunks(
        identifier,
        *,
        markdown=None,
        content_hash='',
        dry_run=False,
    ):
        prepared_chunks.append((identifier, markdown, content_hash, dry_run))
        return True

    monkeypatch.setattr('lib.github_repo.GlobalConfig.DRYRUN', False)

    worker = github_repo.GitHubRepoSyncWorker(
        interval_seconds=300,
        query_fn=fake_query,
        execute_fn=fake_execute,
        client=FakeClient(),
        ensure_storage_fn=lambda: asyncio.sleep(0),
        claim_fn=lambda **_kwargs: asyncio.sleep(0, result=True),
        release_claim_fn=lambda **_kwargs: asyncio.sleep(0),
        prepare_chunks_fn=fake_prepare_chunks,
    )

    result = asyncio.run(worker.run_cycle())

    assert result['stats']['sources_noop'] == 0
    assert result['stats']['chunks_repaired'] == 1
    assert result['stats']['chunks_failed'] == 0
    assert prepared_chunks == [(
        'GitHub:ii/docs@main:guide.md',
        None,
        '',
        False,
    )]


def test_github_sync_worker_skips_unchanged_fetch_and_deactivates_removed(
    monkeypatch,
):
    query_calls = []
    execute_calls = []
    document_fetches = []
    prepared_chunks = []
    changed_content = '# Changed\nnew content'
    new_content = '# New\nnew doc'
    changed_blob_sha = github_repo.hash_github_document_content(changed_content)
    new_blob_sha = github_repo.hash_github_document_content(new_content)

    class FakeClient:
        async def fetch_branch_head(self, owner, repo, branch):
            assert (owner, repo, branch) == ('ii', 'docs', 'main')
            return 'head-2'

        async def fetch_repo_tree(self, owner, repo, head_sha):
            assert (owner, repo, head_sha) == ('ii', 'docs', 'head-2')
            return [
                github_repo.GitHubTreeBlob('same.md', 'blob-same'),
                github_repo.GitHubTreeBlob('changed.md', changed_blob_sha),
                github_repo.GitHubTreeBlob('new.md', new_blob_sha),
                github_repo.GitHubTreeBlob('notes.txt', 'blob-ignore'),
            ]

        async def fetch_raw_text(self, owner, repo, ref, path):
            document_fetches.append((owner, repo, ref, path))
            return {
                'changed.md': changed_content,
                'new.md': new_content,
            }[path]

    async def fake_query(sql, params=None, **kwargs):
        query_calls.append((sql, params, kwargs))
        if f'FROM {github_repo.GITHUB_REPO_TABLE}' in sql:
            return [{
                'id': 'repo-1',
                'owner': 'ii',
                'repo': 'docs',
                'branch': 'main',
                'enabled': True,
                'include_globs': ['*.md'],
                'exclude_globs': [],
                'last_seen_head_sha': 'head-1',
                'last_synced_head_sha': 'head-1',
            }]
        if f'FROM {github_repo.GITHUB_DOCUMENT_TABLE}' in sql:
            return [
                {
                    'id': 'doc-1',
                    'path': 'same.md',
                    'blob_sha': 'blob-same',
                    'content_hash': 'hash-same',
                    'active': True,
                },
                {
                    'id': 'doc-2',
                    'path': 'changed.md',
                    'blob_sha': 'blob-changed-old',
                    'content_hash': 'hash-old',
                    'active': True,
                },
                {
                    'id': 'doc-3',
                    'path': 'removed.md',
                    'blob_sha': 'blob-removed',
                    'content_hash': 'hash-removed',
                    'active': True,
                },
            ]
        if sql.startswith(f'UPDATE {github_repo.GITHUB_DOCUMENT_TABLE}') and 'RETURNING path' in sql:
            assert params == ('repo-1', ['same.md', 'changed.md', 'new.md'])
            return [{'path': 'removed.md'}]
        raise AssertionError(sql)

    async def fake_execute(sql, params=None, **kwargs):
        execute_calls.append((sql, params, kwargs))
        return []

    async def fake_claim(**kwargs):
        return True

    async def fake_release(**kwargs):
        return None

    async def fake_prepare_chunks(
        identifier,
        *,
        markdown=None,
        content_hash='',
        dry_run=False,
    ):
        prepared_chunks.append((identifier, markdown, content_hash, dry_run))
        return True

    monkeypatch.setattr('lib.github_repo.GlobalConfig.DRYRUN', False)

    worker = github_repo.GitHubRepoSyncWorker(
        query_fn=fake_query,
        execute_fn=fake_execute,
        client=FakeClient(),
        ensure_storage_fn=lambda: asyncio.sleep(0),
        claim_fn=fake_claim,
        release_claim_fn=fake_release,
        prepare_chunks_fn=fake_prepare_chunks,
    )

    result = asyncio.run(worker.run_cycle())

    assert result['dataset'] == 'github'
    assert result['stats'] == {
        'sources_checked': 1,
        'sources_synced': 1,
        'sources_noop': 0,
        'docs_seen': 3,
        'docs_inserted': 1,
        'docs_updated': 1,
        'docs_unchanged': 1,
        'docs_skipped': 0,
        'docs_removed': 1,
        'chunks_prepared': 2,
        'chunks_repaired': 1,
        'chunks_failed': 0,
        'chunk_warnings': 0,
        'deferred': 0,
        'errors': 0,
    }
    assert document_fetches == [
        ('ii', 'docs', 'head-2', 'changed.md'),
        ('ii', 'docs', 'head-2', 'new.md'),
    ]
    assert any(
        sql.startswith(f'UPDATE {github_repo.GITHUB_DOCUMENT_TABLE}')
        and 'SET active = TRUE' in sql
        for sql, _, _ in execute_calls
    )
    chunk_deletes = [
        (sql, params, kwargs)
        for sql, params, kwargs in execute_calls
        if sql.startswith(f'DELETE FROM {github_repo.SYS_CHUNKS_TABLE}')
    ]
    assert chunk_deletes == [(
        f'DELETE FROM {github_repo.SYS_CHUNKS_TABLE} '
        f'WHERE document_id = ANY(%s::text[])',
        (['GitHub:ii/docs@main:removed.md'],),
        {'access_mode': 'primary'},
    )]
    upserts = [
        (sql, params, kwargs)
        for sql, params, kwargs in execute_calls
        if sql.startswith(f'INSERT INTO {github_repo.GITHUB_DOCUMENT_TABLE}')
    ]
    assert len(upserts) == 2
    changed_params = upserts[0][1]
    new_params = upserts[1][1]
    assert changed_params[1] == 'changed.md'
    assert changed_params[3] == '# Changed new content'
    assert changed_params[4] == changed_blob_sha
    assert changed_params[5] == changed_blob_sha
    assert changed_params[6] == 'https://github.com/ii/docs/blob/head-2/changed.md'
    assert changed_params[7] == (
        'https://raw.githubusercontent.com/ii/docs/head-2/changed.md'
    )
    assert new_params[1] == 'new.md'
    assert new_params[3] == '# New new doc'
    assert new_params[4] == new_blob_sha
    assert new_params[5] == new_blob_sha
    assert any(
        sql.startswith(f'UPDATE {github_repo.GITHUB_REPO_TABLE}')
        and 'last_synced_head_sha = %s' in sql
        for sql, _, _ in execute_calls
    )
    assert prepared_chunks == [
        ('GitHub:ii/docs@main:same.md', None, '', False),
        (
            'GitHub:ii/docs@main:changed.md',
            changed_content,
            changed_blob_sha,
            False,
        ),
        (
            'GitHub:ii/docs@main:new.md',
            new_content,
            new_blob_sha,
            False,
        ),
    ]


def test_github_sync_worker_skips_oversized_default_text_candidate(
    monkeypatch,
):
    query_calls = []
    execute_calls = []
    document_fetches = []
    content = '# Keep\nsmall doc'
    blob_sha = github_repo.hash_github_document_content(content)

    class FakeClient:
        async def fetch_branch_head(self, owner, repo, branch):
            assert (owner, repo, branch) == ('ii', 'docs', 'main')
            return 'head-2'

        async def fetch_repo_tree(self, owner, repo, head_sha):
            assert (owner, repo, head_sha) == ('ii', 'docs', 'head-2')
            return [
                github_repo.GitHubTreeBlob('keep.md', blob_sha, size=20),
                github_repo.GitHubTreeBlob(
                    'large.txt',
                    'large-blob',
                    size=github_repo.GITHUB_DOCUMENT_MAX_BYTES + 1,
                ),
            ]

        async def fetch_raw_text(self, owner, repo, ref, path):
            document_fetches.append((owner, repo, ref, path))
            return content

    async def fake_query(sql, params=None, **kwargs):
        query_calls.append((sql, params, kwargs))
        if f'FROM {github_repo.GITHUB_DOCUMENT_TABLE}' in sql:
            return []
        if sql.startswith(f'UPDATE {github_repo.GITHUB_DOCUMENT_TABLE}') and 'RETURNING path' in sql:
            return []
        raise AssertionError(sql)

    async def fake_execute(sql, params=None, **kwargs):
        execute_calls.append((sql, params, kwargs))
        return []

    async def fake_prepare_chunks(
        identifier,
        *,
        markdown=None,
        content_hash='',
        dry_run=False,
    ):
        return True

    monkeypatch.setattr('lib.github_repo.GlobalConfig.DRYRUN', False)

    worker = github_repo.GitHubRepoSyncWorker(
        query_fn=fake_query,
        execute_fn=fake_execute,
        client=FakeClient(),
        prepare_chunks_fn=fake_prepare_chunks,
    )

    result = asyncio.run(worker.sync_source({
        'id': 'repo-1',
        'owner': 'ii',
        'repo': 'docs',
        'branch': 'main',
        'enabled': True,
        'include_globs': [],
        'exclude_globs': [],
        'last_seen_head_sha': 'head-1',
        'last_synced_head_sha': 'head-1',
    }))

    assert result['docs_seen'] == 2
    assert result['docs_skipped'] == 1
    assert result['docs_inserted'] == 1
    assert document_fetches == [('ii', 'docs', 'head-2', 'keep.md')]
    deactivations = [
        params
        for sql, params, _kwargs in query_calls
        if sql.startswith(f'UPDATE {github_repo.GITHUB_DOCUMENT_TABLE}')
        and 'NOT (path = ANY' in sql
    ]
    assert deactivations == [('repo-1', ['keep.md'])]
