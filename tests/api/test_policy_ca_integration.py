from pathlib import Path
import uuid

import pytest
from dotenv import load_dotenv

# Ensure TEI/DB settings are loaded before importing runtime modules.
REPO_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(dotenv_path=REPO_ROOT / '.env')

from lib.policy_ca import (
    QueryConfigurationPolicyCA,
    query_policy_ca,
    query_policy_ca_chunks_in_document,
)
from lib.tools import (
    expand_markdown_placeholders,
    fetch_markdown_by_id_for_view,
    get_markdown_by_id,
    get_meta_by_id,
    query_chunks_in_document,
)
from tests.api.policy_ca_data import (
    build_topic_from_content,
    get_policy_ca_sample,
)


pytestmark = pytest.mark.e2e


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture(scope='module')
def policy_sample() -> dict:
    return get_policy_ca_sample()


@pytest.mark.anyio
async def test_query_policy_ca_chunks_in_document_vector_path(policy_sample):
    doc_identifier = f"policy:us-ca:{policy_sample['doc_id']}"
    topic = build_topic_from_content(policy_sample['content'])
    chunks = await query_policy_ca_chunks_in_document(
        doc_identifier,
        topic,
        limit=2,
    )
    assert isinstance(chunks, list)
    assert len(chunks) <= 2
    assert chunks, 'Expected in-document search to return at least one chunk.'
    for item in chunks:
        assert isinstance(item, str)
        assert item.strip()


@pytest.mark.anyio
async def test_query_policy_ca_chunks_in_document_limit_zero(policy_sample):
    doc_identifier = f"policy:us-ca:{policy_sample['doc_id']}"
    topic = build_topic_from_content(policy_sample['content'])
    chunks = await query_policy_ca_chunks_in_document(
        doc_identifier,
        topic,
        limit=0,
    )
    assert chunks == []


@pytest.mark.anyio
async def test_query_policy_ca_chunks_in_document_not_found():
    with pytest.raises(LookupError, match='Document not found'):
        await query_policy_ca_chunks_in_document(
            'policy:us-ca:00000000-0000-0000-0000-000000000000',
            'stormwater control',
            limit=1,
        )


@pytest.mark.anyio
async def test_query_policy_ca_vector_only_real(policy_sample):
    topic = build_topic_from_content(policy_sample['content'])
    config = QueryConfigurationPolicyCA(
        refine_query=False,
        rerank=False,
        refresh=True,
    )
    result = await query_policy_ca(
        [topic],
        max_results=1,
        config=config,
    )
    assert result, 'Vector-only policy_ca query returned no rows.'
    first = result[0]
    assert first['id'].startswith('Policy:US-CA:')


@pytest.mark.anyio
async def test_query_policy_ca_cache_write_handles_date_fields(policy_sample):
    topic = build_topic_from_content(policy_sample['content'])
    unique_topic = f'{topic} {uuid.uuid4().hex[:8]}'
    config = QueryConfigurationPolicyCA(
        refine_query=False,
        rerank=False,
        snippet_chars=331,
        refresh=False,
    )
    result = await query_policy_ca(
        [unique_topic],
        max_results=1,
        config=config,
    )
    assert result, 'Expected query_policy_ca to succeed and write cache.'
    assert result[0]['id'].startswith('Policy:US-CA:')


@pytest.mark.anyio
async def test_iic_agent_query_chunks_dispatches_policy_real(policy_sample):
    doc_identifier = f"policy:us-ca:{policy_sample['doc_id']}"
    topic = build_topic_from_content(policy_sample['content'])
    result = await query_chunks_in_document(
        doc_identifier,
        [topic],
        limit=2,
    )
    assert isinstance(result, list)
    assert len(result) <= 2
    assert result, 'Expected query_chunks_in_document to return chunks.'


@pytest.mark.anyio
async def test_iic_agent_get_meta_dispatches_policy_real(policy_sample):
    doc_identifier = f"policy:us-ca:{policy_sample['doc_id']}"
    display_identifier = f"Policy:US-CA:{policy_sample['doc_id']}"
    result = await get_meta_by_id(doc_identifier)
    assert result['id'] == display_identifier
    extended = result.get('extended') or {}
    assert extended.get('doc_id') == policy_sample['doc_id']


@pytest.mark.anyio
async def test_iic_agent_get_markdown_dispatches_policy_real(policy_sample):
    doc_identifier = f"policy:us-ca:{policy_sample['doc_id']}"
    _, markdown = await get_markdown_by_id(
        doc_identifier,
        return_content=True,
    )
    assert isinstance(markdown, str)
    assert markdown.strip()
    assert '## Content' in markdown


@pytest.mark.anyio
async def test_policy_markdown_return_content_flag_is_response_shape_only(
    policy_sample,
):
    doc_identifier = f"policy:us-ca:{policy_sample['doc_id']}"

    url, markdown = await get_markdown_by_id(
        doc_identifier,
        return_content=False,
    )
    content_url, content_markdown = await get_markdown_by_id(
        doc_identifier,
        return_content=True,
    )

    assert url is None
    assert content_url is None
    assert isinstance(markdown, str) and markdown.strip()
    assert isinstance(content_markdown, str) and content_markdown.strip()
    assert markdown == content_markdown
    assert '## Content' in markdown


@pytest.mark.anyio
async def test_policy_markdown_view_tool_uses_expandable_placeholder(
    policy_sample,
):
    doc_identifier = f"policy:us-ca:{policy_sample['doc_id']}"
    display_identifier = f"Policy:US-CA:{policy_sample['doc_id']}"

    placeholder = await fetch_markdown_by_id_for_view(doc_identifier)
    assert placeholder == f'MARKDOWN: {display_identifier}'

    expanded = await expand_markdown_placeholders(placeholder)
    assert isinstance(expanded, str)
    assert expanded.strip()
    assert expanded != placeholder
    assert '## Content' in expanded
