import pytest

from tests.api.policy_ca_data import (
    build_topic_from_content,
    get_policy_ca_sample,
)
from tests.api.utils import (
    api_path,
    extract_message,
    gemini_token,
    invoke_mcp_tool,
    md_json_path,
    meta_path,
    request,
)


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture(scope='module')
def policy_sample() -> dict:
    return get_policy_ca_sample()


def _build_policy_ca_payload(policy_sample: dict) -> dict:
    return {
        'query': build_topic_from_content(policy_sample['content']),
        'max_results': 3,
        'options': {
            'refine_query': False,
            'rerank': False,
            'bm25_weight': 0.0,
            'vector_weight': 1.0,
            'source_slugs': [policy_sample['source_slug']],
            'min_chars': 0,
            'refresh': True,
        },
    }


def test_policy_ca_query(api_server, policy_sample):
    token = gemini_token(api_server)
    response = request(
        api_server,
        'post',
        api_path('/query/policy-ca'),
        params={'gemini_token': token},
        json=_build_policy_ca_payload(policy_sample),
    )
    assert response.status_code == 200, response.text

    documents = (response.json() or {}).get('documents') or []
    assert documents, 'policy_ca query returned no documents.'

    first_doc = documents[0]
    assert first_doc['id'].startswith('policy_ca:')
    assert isinstance(first_doc.get('url_markdown'), str)
    extended = first_doc.get('extended') or {}
    assert isinstance(extended, dict)
    assert extended.get('doc_text_id')

    meta_resp = request(
        api_server,
        'get',
        meta_path(first_doc['id']),
    )
    assert meta_resp.status_code == 200, meta_resp.text
    meta_payload = meta_resp.json().get('paper') or {}
    assert meta_payload.get('id', '').startswith('policy_ca:')

    markdown_resp = request(
        api_server,
        'get',
        md_json_path(first_doc['id']),
    )
    assert markdown_resp.status_code == 200, markdown_resp.text
    markdown_text = markdown_resp.json().get('markdown') or ''
    assert isinstance(markdown_text, str) and markdown_text.strip()


def test_policy_ca_query_filters_apply(api_server, policy_sample):
    token = gemini_token(api_server)
    payload = _build_policy_ca_payload(policy_sample)
    payload['options'].update({
        'instrument_types': [policy_sample['instrument']],
        'doc_status': [policy_sample['doc_status']],
    })
    response = request(
        api_server,
        'post',
        api_path('/query/policy-ca'),
        params={'gemini_token': token},
        json=payload,
    )
    assert response.status_code == 200, response.text

    documents = (response.json() or {}).get('documents') or []
    assert documents, 'No documents returned with filter constraints.'

    for doc in documents:
        extended = doc.get('extended') or {}
        assert extended.get('instrument') == policy_sample['instrument']
        assert extended.get('doc_status') == policy_sample['doc_status']


def test_policy_ca_query_filter_combinations_apply(api_server, policy_sample):
    token = gemini_token(api_server)
    payload = _build_policy_ca_payload(policy_sample)
    payload['options'].update({
        'source_slug_like': f"{policy_sample['source_slug'].split('_')[0]}%",
        'instrument_types': [policy_sample['instrument']],
        'bindingness': [policy_sample['bindingness']],
        'binding_scope': [policy_sample['binding_scope']],
        'doc_status': [policy_sample['doc_status']],
        'jurisdiction_codes': [policy_sample['jurisdiction_code']],
        'issuing_body_names': [policy_sample['issuing_body']],
    })
    response = request(
        api_server,
        'post',
        api_path('/query/policy-ca'),
        params={'gemini_token': token},
        json=payload,
    )
    assert response.status_code == 200, response.text

    documents = (response.json() or {}).get('documents') or []
    assert documents, 'No documents returned with combined filters.'

    for doc in documents:
        extended = doc.get('extended') or {}
        assert (extended.get('source_slug') or '').startswith(
            policy_sample['source_slug'].split('_')[0]
        )
        assert extended.get('instrument') == policy_sample['instrument']
        assert extended.get('bindingness') == policy_sample['bindingness']
        assert extended.get('binding_scope') == policy_sample['binding_scope']
        assert extended.get('doc_status') == policy_sample['doc_status']
        assert extended.get('jurisdiction_code') == policy_sample['jurisdiction_code']
        assert extended.get('issuing_body') == policy_sample['issuing_body']


def test_policy_ca_query_filters_only_without_topic(api_server, policy_sample):
    token = gemini_token(api_server)
    payload = _build_policy_ca_payload(policy_sample)
    payload['query'] = ''
    payload['options'].update({
        'source_slugs': [policy_sample['source_slug']],
        'instrument_types': [policy_sample['instrument']],
        'doc_status': [policy_sample['doc_status']],
        'bm25_weight': 1.0,
        'vector_weight': 0.0,
    })
    response = request(
        api_server,
        'post',
        api_path('/query/policy-ca'),
        params={'gemini_token': token},
        json=payload,
    )
    assert response.status_code == 200, response.text
    documents = (response.json() or {}).get('documents') or []
    assert documents, 'Expected documents for filters-only policy_ca search.'

    for doc in documents:
        extended = doc.get('extended') or {}
        assert extended.get('instrument') == policy_sample['instrument']
        assert extended.get('doc_status') == policy_sample['doc_status']


def test_policy_ca_query_future_date_range_filters_out_all(api_server, policy_sample):
    token = gemini_token(api_server)
    payload = _build_policy_ca_payload(policy_sample)
    payload['options'].update({
        'date_range_start': '2100',
        'date_range_end': '2101',
    })
    response = request(
        api_server,
        'post',
        api_path('/query/policy-ca'),
        params={'gemini_token': token},
        json=payload,
    )
    assert response.status_code == 200, response.text
    documents = (response.json() or {}).get('documents') or []
    assert documents == []


def test_policy_ca_meta_by_chunk_id(api_server, policy_sample):
    chunk_identifier = f"policy_ca:chunk_id:{policy_sample['chunk_id']}"
    meta_resp = request(
        api_server,
        'get',
        meta_path(chunk_identifier),
    )
    assert meta_resp.status_code == 200, meta_resp.text

    paper = (meta_resp.json() or {}).get('paper') or {}
    extended = paper.get('extended') or {}
    assert paper.get('id', '').startswith('policy_ca:doc_text_id:')
    assert extended.get('chunk_id') == policy_sample['chunk_id']
    assert extended.get('doc_text_id')


def test_policy_ca_markdown_by_chunk_id(api_server, policy_sample):
    chunk_identifier = f"policy_ca:chunk_id:{policy_sample['chunk_id']}"
    markdown_resp = request(
        api_server,
        'get',
        md_json_path(chunk_identifier),
    )
    assert markdown_resp.status_code == 200, markdown_resp.text
    markdown_text = (markdown_resp.json() or {}).get('markdown') or ''
    assert isinstance(markdown_text, str) and markdown_text.strip()
    assert '## Content' in markdown_text


def test_policy_ca_meta_invalid_chunk_id_returns_400(api_server):
    response = request(
        api_server,
        'get',
        meta_path('policy_ca:chunk_id:not-a-uuid'),
    )
    assert response.status_code == 400, response.text


def test_policy_ca_query_vector_only(api_server, policy_sample):
    token = gemini_token(api_server)
    payload = _build_policy_ca_payload(policy_sample)
    payload['options'].update({
        'bm25_weight': 0.0,
        'vector_weight': 1.0,
        'rerank': False,
    })
    response = request(
        api_server,
        'post',
        api_path('/query/policy-ca'),
        params={'gemini_token': token},
        json=payload,
    )
    assert response.status_code == 200, response.text

    documents = (response.json() or {}).get('documents') or []
    assert documents, 'Vector-only policy_ca query returned no documents.'
    assert documents[0].get('id', '').startswith('policy_ca:')


def test_policy_ca_query_hybrid_weighted(api_server, policy_sample):
    token = gemini_token(api_server)
    payload = _build_policy_ca_payload(policy_sample)
    payload['options'].update({
        'bm25_weight': 0.6,
        'vector_weight': 0.4,
        'hybrid_strategy': 'weighted',
        'rerank': False,
    })
    response = request(
        api_server,
        'post',
        api_path('/query/policy-ca'),
        params={'gemini_token': token},
        json=payload,
    )
    assert response.status_code == 200, response.text
    documents = (response.json() or {}).get('documents') or []
    assert documents, 'Hybrid-weighted policy_ca query returned no documents.'
    assert documents[0].get('id', '').startswith('policy_ca:')


@pytest.mark.anyio
async def test_mcp_policy_ca_query(api_server, policy_sample):
    api_server.reset_log_cursor()
    arguments = {
        'query': build_topic_from_content(policy_sample['content']),
        'max_results': 2,
        'options': {
            'refine_query': False,
            'rerank': False,
            'bm25_weight': 0.0,
            'vector_weight': 1.0,
            'source_slugs': [policy_sample['source_slug']],
            'min_chars': 0,
            'refresh': True,
        },
    }
    result = await invoke_mcp_tool(
        api_server,
        'API_MCP_SERVER_PORT',
        'query_policy_ca',
        arguments,
    )
    if result.isError:
        message = extract_message(result)
        pytest.fail(f'MCP tool returned error: {message or result.content}')

    structured = result.structuredContent or {}
    documents = structured.get('documents')
    assert isinstance(documents, list) and documents, (
        'No documents returned from MCP policy_ca query.'
    )

    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"


@pytest.mark.anyio
async def test_mcp_policy_ca_markdown(api_server, policy_sample):
    api_server.reset_log_cursor()
    query_arguments = {
        'query': build_topic_from_content(policy_sample['content']),
        'max_results': 1,
        'options': {
            'refine_query': False,
            'rerank': False,
            'bm25_weight': 0.0,
            'vector_weight': 1.0,
            'source_slugs': [policy_sample['source_slug']],
            'min_chars': 0,
            'refresh': True,
        },
    }
    query_result = await invoke_mcp_tool(
        api_server,
        'API_MCP_SERVER_PORT',
        'query_policy_ca',
        query_arguments,
    )
    if query_result.isError:
        message = extract_message(query_result)
        pytest.fail(f'MCP tool returned error: {message or query_result.content}')

    query_structured = query_result.structuredContent or {}
    documents = query_structured.get('documents') or []
    assert documents, 'No policy documents returned from MCP query.'

    identifier = (documents[0].get('id') or '').strip()
    assert identifier, 'MCP policy query result has no id.'

    markdown_result = await invoke_mcp_tool(
        api_server,
        'API_MCP_SERVER_PORT',
        'get_document_markdown',
        {'identifier': identifier},
    )
    if markdown_result.isError:
        message = extract_message(markdown_result)
        pytest.fail(
            f'MCP markdown tool returned error: {message or markdown_result.content}'
        )

    markdown_structured = markdown_result.structuredContent or {}
    markdown = markdown_structured.get('markdown') or ''
    assert isinstance(markdown, str) and markdown.strip()

    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"
