import asyncio
import uuid
from pathlib import Path

import pytest
from dotenv import load_dotenv


REPO_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(dotenv_path=REPO_ROOT / '.env')

from lib.db import execute_query, table_name
from lib.github_repo import (
    GITHUB_DOCUMENT_TABLE,
    GITHUB_REPO_TABLE,
    build_github_identifier,
    ensure_github_repo_storage,
    hash_github_document_content,
)
from lib.tools import ensure_document_chunk_storage
from tests.api.utils import (
    api_path,
    extract_message,
    invoke_mcp_tool,
    llm_api_key,
    meta_path,
    request,
)


pytestmark = pytest.mark.e2e

SYS_CHUNKS_TABLE = table_name('sys_chunks')


async def _delete_repo(owner: str, repo: str, branch: str, identifier: str) -> None:
    await execute_query(
        f'DELETE FROM {SYS_CHUNKS_TABLE} WHERE document_id = %s',
        (identifier,),
        access_mode='primary',
    )
    await execute_query(
        f"""
        DELETE FROM {GITHUB_REPO_TABLE}
        WHERE owner = %s
          AND repo = %s
          AND branch = %s
        """.strip(),
        (owner, repo, branch),
        access_mode='primary',
    )


@pytest.fixture
def github_repo_spec() -> dict[str, str]:
    suffix = uuid.uuid4().hex[:8]
    owner = 'e2e-github'
    repo = f'commons-{suffix}'
    branch = 'main'
    path = 'docs/gpu-setup.md'
    identifier = build_github_identifier(owner, repo, branch, path)
    yield {
        'owner': owner,
        'repo': repo,
        'branch': branch,
        'path': path,
        'identifier': identifier,
    }
    asyncio.run(_delete_repo(owner, repo, branch, identifier))


@pytest.fixture
def github_sample(github_repo_spec) -> dict[str, str]:
    owner = github_repo_spec['owner']
    repo = github_repo_spec['repo']
    branch = github_repo_spec['branch']
    path = github_repo_spec['path']
    identifier = github_repo_spec['identifier']
    content = (
        '# GPU Setup Guide\n\n'
        'This repository explains CUDA driver installation, '
        'GPU runtime setup, Linux inference deployment, and model serving.'
    )
    content_hash = hash_github_document_content(content)
    asyncio.run(ensure_github_repo_storage())
    source_rows = asyncio.run(
        execute_query(
            f"""
            INSERT INTO {GITHUB_REPO_TABLE} (
                owner,
                repo,
                branch,
                enabled,
                include_globs,
                exclude_globs
            )
            VALUES (%s, %s, %s, TRUE, ARRAY['*.md']::text[], ARRAY[]::text[])
            ON CONFLICT (owner, repo, branch) DO UPDATE
            SET enabled = TRUE,
                updated_at = CURRENT_TIMESTAMP
            RETURNING id::text AS id
            """.strip(),
            (owner, repo, branch),
            access_mode='primary',
        )
    )
    repo_id = source_rows[0]['id']
    asyncio.run(
        execute_query(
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
                updated_at = CURRENT_TIMESTAMP
            """.strip(),
            (
                repo_id,
                path,
                'GPU Setup Guide',
                ' '.join(content.split()),
                content_hash,
                f'blob-{repo}',
                f'https://github.com/{owner}/{repo}/blob/{branch}/{path}',
                f'https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}',
                f'commit-{repo}',
            ),
            access_mode='primary',
        )
    )
    asyncio.run(ensure_document_chunk_storage())
    asyncio.run(
        execute_query(
            f"""
            INSERT INTO {SYS_CHUNKS_TABLE} (
                document_id,
                chunk_id,
                content_hash,
                content,
                vector
            )
            VALUES (%s, 0, %s, %s, quantize_to_rabitq8(%s::vector))
            ON CONFLICT (document_id, chunk_id) DO UPDATE
            SET content_hash = EXCLUDED.content_hash,
                content = EXCLUDED.content,
                vector = EXCLUDED.vector,
                updated_at = CURRENT_TIMESTAMP
            """.strip(),
            (
                identifier,
                content_hash,
                content,
                [0.01] * 256,
            ),
            access_mode='primary',
        )
    )
    return {
        **github_repo_spec,
        'content': content,
        'topic': 'CUDA driver installation GPU runtime Linux inference',
    }


def test_github_repo_management_crud(api_server, github_repo_spec):
    token = llm_api_key(api_server)
    repo_slug = f"{github_repo_spec['owner']}/{github_repo_spec['repo']}"

    create_resp = request(
        api_server,
        'post',
        api_path('/github/repos'),
        params={'llm_api_key': token},
        json={
            'repos': [{
                'repo': repo_slug,
                'branch': github_repo_spec['branch'],
                'include_globs': ['*.md'],
                'exclude_globs': [],
                'enabled': True,
            }],
        },
    )
    assert create_resp.status_code == 200, create_resp.text
    created = (create_resp.json() or {}).get('repos') or []
    assert created
    assert created[0]['owner'] == github_repo_spec['owner']
    assert created[0]['repo'] == github_repo_spec['repo']
    assert created[0]['branch'] == github_repo_spec['branch']

    list_resp = request(
        api_server,
        'get',
        api_path('/github/repos'),
        params={'llm_api_key': token},
    )
    assert list_resp.status_code == 200, list_resp.text
    listed = (list_resp.json() or {}).get('repos') or []
    assert any(
        row['owner'] == github_repo_spec['owner']
        and row['repo'] == github_repo_spec['repo']
        and row['branch'] == github_repo_spec['branch']
        for row in listed
    )

    delete_resp = request(
        api_server,
        'delete',
        api_path('/github/repos'),
        params={'llm_api_key': token},
        json={
            'repos': [{
                'repo': repo_slug,
                'branch': github_repo_spec['branch'],
            }],
        },
    )
    assert delete_resp.status_code == 200, delete_resp.text
    deleted = (delete_resp.json() or {}).get('deleted') or []
    assert deleted
    assert deleted[0]['owner'] == github_repo_spec['owner']
    assert deleted[0]['repo'] == github_repo_spec['repo']


def test_github_meta_route(api_server, github_sample):
    meta_resp = request(
        api_server,
        'get',
        meta_path(github_sample['identifier']),
    )
    assert meta_resp.status_code == 200, meta_resp.text
    paper = (meta_resp.json() or {}).get('paper') or {}
    assert paper.get('id') == github_sample['identifier']
    assert paper.get('title') == 'GPU Setup Guide'
    assert paper.get('extended', {}).get('path') == github_sample['path']


def test_github_query_route(api_server, github_sample):
    token = llm_api_key(api_server)
    response = request(
        api_server,
        'post',
        api_path('/query/github'),
        params={'llm_api_key': token},
        json={
            'topic': github_sample['topic'],
            'max_results': 3,
            'options': {
                'refine_query': False,
                'rerank': False,
                'repos': [f"{github_sample['owner']}/{github_sample['repo']}"],
                'branch': github_sample['branch'],
                'snippet_chars': 160,
            },
        },
    )
    assert response.status_code == 200, response.text
    documents = (response.json() or {}).get('documents') or []
    assert documents, 'GitHub query returned no documents.'
    first_doc = documents[0]
    assert first_doc['id'] == github_sample['identifier']
    assert first_doc['title'] == 'GPU Setup Guide'
    assert first_doc['url_source'].startswith('https://github.com/')
    assert first_doc['extended']['path'] == github_sample['path']


@pytest.mark.anyio
async def test_mcp_github_query_route(api_server, github_sample):
    result = await invoke_mcp_tool(
        api_server,
        'query_github',
        {
            'topic': github_sample['topic'],
            'max_results': 3,
            'options': {
                'refine_query': False,
                'rerank': False,
                'repos': [f"{github_sample['owner']}/{github_sample['repo']}"],
                'branch': github_sample['branch'],
                'snippet_chars': 160,
            },
        },
    )
    if result.isError:
        message = extract_message(result)
        pytest.fail(f'MCP GitHub query returned error: {message or result.content}')

    structured = result.structuredContent or {}
    documents = structured.get('documents') or []
    assert documents, 'MCP GitHub query returned no documents.'
    first_doc = documents[0]
    assert first_doc['id'] == github_sample['identifier']
    assert first_doc['title'] == 'GPU Setup Guide'
    assert first_doc['extended']['path'] == github_sample['path']
