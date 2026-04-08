from pathlib import Path
import uuid

import pytest
from dotenv import load_dotenv

# Ensure TEI/DB settings are loaded before importing runtime modules.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=PROJECT_ROOT / '.env')

from lib.retrieval.policy_ca import (
    QueryConfigurationPolicyCA,
    query_policy_ca,
    query_policy_ca_chunks_in_document,
)
from api.lib.iic_agent import get_markdown_by_id, get_meta_by_id, query_chunks_in_document
from lib.retrieval.shared import parse_identifier
from tests.policy_ca_data import build_topic_from_content, get_policy_ca_sample


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture(scope='module')
def policy_sample() -> dict:
    return get_policy_ca_sample()


def test_parse_identifier_policy_ca_doc_text_id(policy_sample):
    doc_text_id = policy_sample['doc_text_id']
    source, id_type, value = parse_identifier(
        f'policy_ca:doc_text_id:{doc_text_id}'
    )
    assert source == 'policy_ca'
    assert id_type == 'doc_text_id'
    assert value == doc_text_id


def test_parse_identifier_policy_ca_chunk_id(policy_sample):
    chunk_id = policy_sample['chunk_id']
    source, id_type, value = parse_identifier(
        f'policy_ca:chunk_id:{chunk_id}'
    )
    assert source == 'policy_ca'
    assert id_type == 'chunk_id'
    assert value == chunk_id


def test_parse_identifier_policy_ca_invalid_uuid():
    with pytest.raises(ValueError):
        parse_identifier('policy_ca:doc_text_id:not-a-uuid')


@pytest.mark.anyio
async def test_query_policy_ca_chunks_in_document_vector_path(policy_sample):
    chunk_identifier = f"policy_ca:chunk_id:{policy_sample['chunk_id']}"
    topic = build_topic_from_content(policy_sample['content'])
    chunks = await query_policy_ca_chunks_in_document(
        chunk_identifier,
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
    doc_identifier = f"policy_ca:doc_text_id:{policy_sample['doc_text_id']}"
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
            'policy_ca:doc_text_id:00000000-0000-0000-0000-000000000000',
            'stormwater control',
            limit=1,
        )


@pytest.mark.anyio
async def test_query_policy_ca_vector_only_real(policy_sample):
    topic = build_topic_from_content(policy_sample['content'])
    config = QueryConfigurationPolicyCA(
        refine_query=False,
        rerank=False,
        bm25_weight=0.0,
        vector_weight=1.0,
        source_slugs=[policy_sample['source_slug']] or None,
        refresh=True,
    )
    result = await query_policy_ca(
        {'sentences': [topic], 'keywords': []},
        max_results=1,
        config=config,
    )
    assert result, 'Vector-only policy_ca query returned no rows.'
    first = result[0]
    assert first['id'].startswith('policy_ca:doc_text_id:')


@pytest.mark.anyio
async def test_query_policy_ca_cache_write_handles_date_fields(policy_sample):
    topic = build_topic_from_content(policy_sample['content'])
    unique_topic = f'{topic} {uuid.uuid4().hex[:8]}'
    config = QueryConfigurationPolicyCA(
        refine_query=False,
        rerank=False,
        bm25_weight=0.0,
        vector_weight=1.0,
        source_slugs=[policy_sample['source_slug']] or None,
        snippet_chars=331,
        refresh=False,
    )
    result = await query_policy_ca(
        {'sentences': [unique_topic], 'keywords': []},
        max_results=1,
        config=config,
    )
    assert result, 'Expected query_policy_ca to succeed and write cache.'
    assert result[0]['id'].startswith('policy_ca:doc_text_id:')


@pytest.mark.anyio
async def test_iic_agent_query_chunks_dispatches_policy_real(policy_sample):
    doc_identifier = f"policy_ca:doc_text_id:{policy_sample['doc_text_id']}"
    topic = build_topic_from_content(policy_sample['content'])
    result = await query_chunks_in_document(
        doc_identifier,
        topic,
        limit=2,
    )
    assert isinstance(result, list)
    assert len(result) <= 2
    assert result, 'Expected query_chunks_in_document to return chunks.'


@pytest.mark.anyio
async def test_iic_agent_get_meta_dispatches_policy_real(policy_sample):
    doc_identifier = f"policy_ca:doc_text_id:{policy_sample['doc_text_id']}"
    result = await get_meta_by_id(doc_identifier)
    assert result['id'] == doc_identifier
    extended = result.get('extended') or {}
    assert extended.get('doc_text_id') == policy_sample['doc_text_id']


@pytest.mark.anyio
async def test_iic_agent_get_meta_by_chunk_dispatches_policy_real(policy_sample):
    chunk_identifier = f"policy_ca:chunk_id:{policy_sample['chunk_id']}"
    result = await get_meta_by_id(chunk_identifier)
    assert result['id'].startswith('policy_ca:doc_text_id:')
    extended = result.get('extended') or {}
    assert extended.get('chunk_id') == policy_sample['chunk_id']


@pytest.mark.anyio
async def test_iic_agent_get_markdown_dispatches_policy_real(policy_sample):
    doc_identifier = f"policy_ca:doc_text_id:{policy_sample['doc_text_id']}"
    _, markdown = await get_markdown_by_id(
        doc_identifier,
        force_fetch=True,
    )
    assert isinstance(markdown, str)
    assert markdown.strip()
    assert '## Content' in markdown
