import json
import uuid

import pytest
import requests
from a2a.utils.constants import DEFAULT_RPC_URL

from tests.api.conftest import log_httpie_command
from tests.api.policy_ca_data import (
    build_topic_from_content,
    get_policy_ca_sample,
)
from tests.api.utils import gemini_token


A2A_RPC_PATH = DEFAULT_RPC_URL


@pytest.fixture(scope='module')
def policy_sample() -> dict:
    return get_policy_ca_sample()


def _post_a2a_data(api_server, method: str, params: dict) -> dict:
    port = int(api_server.env['API_A2A_SERVER_PORT'])
    url = f'http://127.0.0.1:{port}{A2A_RPC_PATH}'
    payload = {
        'jsonrpc': '2.0',
        'id': str(uuid.uuid4()),
        'method': 'message/send',
        'params': {
            'message': {
                'message_id': str(uuid.uuid4()),
                'context_id': str(uuid.uuid4()),
                'role': 'user',
                'parts': [{
                    'kind': 'data',
                    'data': {
                        'method': method,
                        'params': params,
                    },
                }],
            },
            'configuration': {
                'blocking': True,
                'acceptedOutputModes': ['application/json', 'text/plain'],
            },
        },
    }
    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'GEMINI_API_KEY': gemini_token(api_server),
    }
    log_httpie_command('POST', url, headers=headers, json_body=payload)
    response = requests.post(url, json=payload, headers=headers, timeout=120)
    warnings = api_server.drain_warnings()
    assert not warnings, f"A2A server warnings/errors: {'; '.join(warnings)}"
    assert response.status_code == 200, response.text
    return response.json()


def _extract_a2a_data_json(a2a_response: dict) -> dict:
    result = a2a_response.get('result') or {}
    assert result.get('kind') == 'message', a2a_response
    parts = result.get('parts') or []
    assert parts, a2a_response
    text = parts[0].get('text')
    assert isinstance(text, str) and text.strip(), a2a_response
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise AssertionError(f'Expected JSON text from A2A, got: {text}') from exc


def _query_policy_documents_via_a2a(
    api_server,
    topic: str,
    max_results: int = 2,
) -> list[dict]:
    response = _post_a2a_data(
        api_server,
        'query_policy_ca_documents',
        {
            'topic': topic,
            'max_results': max_results,
        },
    )
    payload = _extract_a2a_data_json(response)
    documents = payload.get('documents') or []
    return documents


def _assert_a2a_data_error(payload: dict, expected_substring: str) -> None:
    error_text = payload.get('error') or ''
    assert isinstance(error_text, str), payload
    assert expected_substring in error_text, payload


def test_policy_ca_a2a_data_query_meta_markdown(api_server, policy_sample):
    topic = build_topic_from_content(policy_sample['content'])
    documents = _query_policy_documents_via_a2a(api_server, topic, max_results=2)
    assert documents, 'A2A policy query returned no documents.'

    document_id = (documents[0].get('id') or '').strip()
    assert document_id, 'A2A policy query result has no document id.'

    meta_response = _post_a2a_data(
        api_server,
        'get_document_meta',
        {'id': document_id},
    )
    meta_payload = _extract_a2a_data_json(meta_response)
    metadata = meta_payload.get('metadata') or {}
    assert metadata.get('id', '').startswith('policy_ca:')

    markdown_response = _post_a2a_data(
        api_server,
        'get_document_markdown',
        {'id': document_id},
    )
    markdown_payload = _extract_a2a_data_json(markdown_response)
    markdown = markdown_payload.get('markdown') or ''
    assert isinstance(markdown, str) and markdown.strip()


def test_policy_ca_a2a_data_meta_by_chunk_id(api_server, policy_sample):
    response = _post_a2a_data(
        api_server,
        'get_document_meta',
        {'id': f"policy_ca:chunk_id:{policy_sample['chunk_id']}"},
    )
    payload = _extract_a2a_data_json(response)
    metadata = payload.get('metadata') or {}
    assert metadata.get('id', '').startswith('policy_ca:doc_text_id:')
    extended = metadata.get('extended') or {}
    assert extended.get('chunk_id') == policy_sample['chunk_id']


def test_policy_ca_a2a_data_query_document_chunks(api_server, policy_sample):
    doc_identifier = f"policy_ca:doc_text_id:{policy_sample['doc_text_id']}"
    response_by_doc = _post_a2a_data(
        api_server,
        'query_document_chunks',
        {
            'id': doc_identifier,
            'topic_or_keyword': build_topic_from_content(policy_sample['content']),
            'limit': 2,
        },
    )
    payload_by_doc = _extract_a2a_data_json(response_by_doc)
    chunks_by_doc = payload_by_doc.get('chunks')
    assert isinstance(chunks_by_doc, list)
    assert chunks_by_doc
    for item in chunks_by_doc:
        assert isinstance(item, str)

    response_by_chunk = _post_a2a_data(
        api_server,
        'query_document_chunks',
        {
            'id': f"policy_ca:chunk_id:{policy_sample['chunk_id']}",
            'topic_or_keyword': build_topic_from_content(policy_sample['content']),
            'limit': 2,
        },
    )
    payload_by_chunk = _extract_a2a_data_json(response_by_chunk)
    chunks_by_chunk = payload_by_chunk.get('chunks')
    assert isinstance(chunks_by_chunk, list)
    assert chunks_by_chunk
    for item in chunks_by_chunk:
        assert isinstance(item, str)


def test_policy_ca_a2a_data_query_document_chunks_missing_id(api_server):
    response = _post_a2a_data(
        api_server,
        'query_document_chunks',
        {
            'topic_or_keyword': 'stormwater management',
            'limit': 2,
        },
    )
    payload = _extract_a2a_data_json(response)
    _assert_a2a_data_error(payload, 'Missing required field in params: document id')


def test_policy_ca_a2a_data_query_document_chunks_missing_topic(
    api_server, policy_sample
):
    doc_identifier = f"policy_ca:doc_text_id:{policy_sample['doc_text_id']}"
    response = _post_a2a_data(
        api_server,
        'query_document_chunks',
        {
            'id': doc_identifier,
            'limit': 2,
        },
    )
    payload = _extract_a2a_data_json(response)
    _assert_a2a_data_error(payload, 'Missing required field in params: topic_or_keyword')


def test_policy_ca_a2a_data_query_document_chunks_invalid_limit(
    api_server, policy_sample
):
    doc_identifier = f"policy_ca:doc_text_id:{policy_sample['doc_text_id']}"
    response = _post_a2a_data(
        api_server,
        'query_document_chunks',
        {
            'id': doc_identifier,
            'topic_or_keyword': 'stormwater management',
            'limit': 'not-an-int',
        },
    )
    payload = _extract_a2a_data_json(response)
    _assert_a2a_data_error(payload, "Parameter 'limit' must be an integer")


def test_policy_ca_a2a_data_query_document_chunks_non_positive_limit(
    api_server, policy_sample
):
    doc_identifier = f"policy_ca:doc_text_id:{policy_sample['doc_text_id']}"
    response = _post_a2a_data(
        api_server,
        'query_document_chunks',
        {
            'id': doc_identifier,
            'topic_or_keyword': 'stormwater management',
            'limit': 0,
        },
    )
    payload = _extract_a2a_data_json(response)
    _assert_a2a_data_error(payload, "Parameter 'limit' must be greater than 0")


def test_policy_ca_a2a_data_query_document_chunks_not_found(api_server):
    response = _post_a2a_data(
        api_server,
        'query_document_chunks',
        {
            'id': 'policy_ca:doc_text_id:00000000-0000-0000-0000-000000000000',
            'topic_or_keyword': 'stormwater management',
            'limit': 2,
        },
    )
    payload = _extract_a2a_data_json(response)
    _assert_a2a_data_error(payload, 'Execution failed: Document not found')
