import pytest

from tests.api.policy_data import (
    build_topic_from_content,
    get_policy_sample,
)
from tests.api.utils import (
    api_path,
    extract_message,
    llm_api_key,
    invoke_mcp_tool,
    md_json_path,
    meta_path,
    request,
    root_path,
)


pytestmark = pytest.mark.e2e


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture(scope='module')
def policy_sample() -> dict:
    return get_policy_sample()


@pytest.fixture(scope='module')
def policy_state_samples() -> dict[str, dict]:
    return {
        jurisdiction: get_policy_sample(jurisdiction)
        for jurisdiction in ('US-CA', 'US-TX', 'US-WA')
    }


def _build_policy_payload(
    policy_sample: dict,
    *,
    jurisdictions: list[str] | None = None,
) -> dict:
    options = {
        'refine_query': False,
        'rerank': False,
        'refresh': True,
    }
    if jurisdictions is not None:
        options['jurisdictions'] = jurisdictions
    return {
        'topic': build_topic_from_content(policy_sample['content']),
        'max_results': 3,
        'options': options,
    }


def test_policy_query_filters_california(api_server, policy_sample):
    token = llm_api_key(api_server)
    response = request(
        api_server,
        'post',
        api_path('/query/policy'),
        params={'llm_api_key': token},
        json=_build_policy_payload(policy_sample, jurisdictions=['US-CA']),
    )
    assert response.status_code == 200, response.text

    documents = (response.json() or {}).get('documents') or []
    assert documents, 'policy CA query returned no documents.'

    first_doc = documents[0]
    assert first_doc['id'].startswith('Policy:US-CA:')
    assert isinstance(first_doc.get('url'), str)
    assert 'url_ii' not in first_doc
    assert isinstance(first_doc.get('url_markdown'), str)
    extended = first_doc.get('extended') or {}
    assert isinstance(extended, dict)
    assert extended.get('doc_id')
    assert 'chunk_id' not in extended

    meta_resp = request(
        api_server,
        'get',
        meta_path(first_doc['id']),
    )
    assert meta_resp.status_code == 200, meta_resp.text
    meta_payload = meta_resp.json().get('paper') or {}
    assert meta_payload.get('id', '').startswith('Policy:US-CA:')

    markdown_resp = request(
        api_server,
        'get',
        md_json_path(first_doc['id']),
    )
    assert markdown_resp.status_code == 200, markdown_resp.text
    markdown_text = markdown_resp.json().get('markdown') or ''
    assert isinstance(markdown_text, str) and markdown_text.strip()


@pytest.mark.parametrize('jurisdiction', ['US-CA', 'US-TX', 'US-WA'])
def test_policy_query_jurisdiction_filters(
    api_server,
    policy_state_samples,
    jurisdiction,
):
    token = llm_api_key(api_server)
    sample = policy_state_samples[jurisdiction]
    response = request(
        api_server,
        'post',
        api_path('/query/policy'),
        params={'llm_api_key': token},
        json=_build_policy_payload(sample, jurisdictions=[jurisdiction]),
    )
    assert response.status_code == 200, response.text

    documents = (response.json() or {}).get('documents') or []
    assert documents, f'{jurisdiction} policy query returned no documents.'
    assert documents[0]['id'].startswith(f'Policy:{jurisdiction}:')


def test_policy_generic_query_route(api_server, policy_sample):
    token = llm_api_key(api_server)
    response = request(
        api_server,
        'post',
        api_path('/query/policy'),
        params={'llm_api_key': token},
        json=_build_policy_payload(policy_sample),
    )
    assert response.status_code == 200, response.text
    documents = (response.json() or {}).get('documents') or []
    assert documents
    assert documents[0]['id'].startswith('Policy:')


@pytest.mark.parametrize(
    'path',
    ['/query/policy-ca', '/query/policy-tx', '/query/policy-wa'],
)
def test_policy_state_query_routes_are_not_public_api(api_server, path):
    response = request(
        api_server,
        'post',
        api_path(path),
        json={
            'topic': 'state policy',
            'max_results': 1,
            'options': {
                'refine_query': False,
                'rerank': False,
                'refresh': True,
            },
        },
    )
    assert response.status_code == 404, response.text


def test_policy_openapi_exposes_only_generic_query_route(api_server):
    response = request(api_server, 'get', root_path('/openapi.json'))
    assert response.status_code == 200, response.text
    paths = (response.json() or {}).get('paths') or {}
    assert '/api/query/policy' in paths
    assert '/api/query/policy-ca' not in paths
    assert '/api/query/policy-tx' not in paths
    assert '/api/query/policy-wa' not in paths


def test_policy_meta_by_doc_id(api_server, policy_sample):
    doc_identifier = f"policy:us-ca:{policy_sample['doc_id']}"
    meta_resp = request(
        api_server,
        'get',
        meta_path(doc_identifier),
    )
    assert meta_resp.status_code == 200, meta_resp.text

    paper = (meta_resp.json() or {}).get('paper') or {}
    extended = paper.get('extended') or {}
    assert paper.get('id', '').startswith('Policy:US-CA:')
    assert extended.get('doc_id') == policy_sample['doc_id']
    assert 'chunk_id' not in extended


def test_policy_markdown_by_doc_id(api_server, policy_sample):
    doc_identifier = f"policy:us-ca:{policy_sample['doc_id']}"
    markdown_resp = request(
        api_server,
        'get',
        md_json_path(doc_identifier),
    )
    assert markdown_resp.status_code == 200, markdown_resp.text
    markdown_text = (markdown_resp.json() or {}).get('markdown') or ''
    assert isinstance(markdown_text, str) and markdown_text.strip()
    assert '## Content' in markdown_text


def test_policy_meta_invalid_doc_id_returns_400(api_server):
    response = request(
        api_server,
        'get',
        meta_path('policy:us-ca:not-a-uuid'),
    )
    assert response.status_code == 400, response.text


def test_policy_query_vector_only(api_server, policy_sample):
    token = llm_api_key(api_server)
    payload = _build_policy_payload(policy_sample, jurisdictions=['US-CA'])
    payload['options'].update({'rerank': False})
    response = request(
        api_server,
        'post',
        api_path('/query/policy'),
        params={'llm_api_key': token},
        json=payload,
    )
    assert response.status_code == 200, response.text

    documents = (response.json() or {}).get('documents') or []
    assert documents, 'Vector-only policy CA query returned no documents.'
    assert documents[0].get('id', '').startswith('Policy:US-CA:')


@pytest.mark.anyio
async def test_mcp_policy_query_filters_california(api_server, policy_sample):
    api_server.reset_log_cursor()
    arguments = {
        'topic': build_topic_from_content(policy_sample['content']),
        'max_results': 2,
        'options': {
            'refine_query': False,
            'rerank': False,
            'refresh': True,
            'jurisdictions': ['US-CA'],
        },
    }
    result = await invoke_mcp_tool(
        api_server,
        'query_policy',
        arguments,
    )
    if result.isError:
        message = extract_message(result)
        pytest.fail(f'MCP tool returned error: {message or result.content}')

    structured = result.structuredContent or {}
    documents = structured.get('documents')
    assert isinstance(documents, list) and documents, (
        'No documents returned from MCP policy CA query.'
    )

    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"


@pytest.mark.anyio
@pytest.mark.parametrize('jurisdiction', ['US-CA', 'US-TX', 'US-WA'])
async def test_mcp_policy_state_query(
    api_server,
    policy_state_samples,
    jurisdiction,
):
    api_server.reset_log_cursor()
    sample = policy_state_samples[jurisdiction]
    arguments = {
        'topic': build_topic_from_content(sample['content']),
        'max_results': 2,
        'options': {
            'refine_query': False,
            'rerank': False,
            'refresh': True,
            'jurisdictions': [jurisdiction],
        },
    }
    result = await invoke_mcp_tool(
        api_server,
        'query_policy',
        arguments,
    )
    if result.isError:
        message = extract_message(result)
        pytest.fail(f'MCP tool returned error: {message or result.content}')

    structured = result.structuredContent or {}
    documents = structured.get('documents')
    assert isinstance(documents, list) and documents
    assert documents[0]['id'].startswith(f'Policy:{jurisdiction}:')

    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"


@pytest.mark.anyio
async def test_mcp_policy_generic_query(api_server, policy_sample):
    api_server.reset_log_cursor()
    result = await invoke_mcp_tool(
        api_server,
        'query_policy',
        {
            'topic': build_topic_from_content(policy_sample['content']),
            'max_results': 2,
            'options': {
                'refine_query': False,
                'rerank': False,
                'refresh': True,
            },
        },
    )
    if result.isError:
        message = extract_message(result)
        pytest.fail(f'MCP tool returned error: {message or result.content}')

    documents = (result.structuredContent or {}).get('documents')
    assert isinstance(documents, list) and documents
    assert documents[0]['id'].startswith('Policy:')

    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"


@pytest.mark.anyio
async def test_mcp_policy_query_then_markdown(api_server, policy_sample):
    api_server.reset_log_cursor()
    query_arguments = {
        'topic': build_topic_from_content(policy_sample['content']),
        'max_results': 1,
        'options': {
            'refine_query': False,
            'rerank': False,
            'refresh': True,
            'jurisdictions': ['US-CA'],
        },
    }
    query_result = await invoke_mcp_tool(
        api_server,
        'query_policy',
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
