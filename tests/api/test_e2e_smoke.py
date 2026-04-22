import json
import uuid

import pytest
import requests

from tests.api.conftest import log_httpie_command
from tests.api.policy_ca_data import (
    build_topic_from_content,
    get_policy_ca_sample,
)
from tests.api.utils import (
    a2a_path,
    api_path,
    extract_message,
    invoke_mcp_tool,
    llm_api_key,
    md_json_path,
    meta_path,
    request,
)


pytestmark = [pytest.mark.e2e, pytest.mark.smoke]


ARXIV_IDENTIFIER = 'arxiv:2411.01830'
PUBMED_IDENTIFIER = 'pubmed:PMC10554290'


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture(scope='module')
def policy_sample() -> dict:
    return get_policy_ca_sample()


def _post_a2a_data(api_server, method: str, params: dict) -> dict:
    url = f'http://127.0.0.1:{api_server.port}{a2a_path()}'
    payload = {
        'jsonrpc': '2.0',
        'id': str(uuid.uuid4()),
        'method': 'SendMessage',
        'params': {
            'message': {
                'message_id': str(uuid.uuid4()),
                'context_id': str(uuid.uuid4()),
                'role': 'ROLE_USER',
                'parts': [{
                    'data': {
                        'method': method,
                        'params': params,
                    },
                }],
            },
            'configuration': {
                'returnImmediately': False,
                'acceptedOutputModes': ['application/json', 'text/plain'],
            },
        },
    }
    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'A2A-Version': '1.0',
        'AZURE_OPENAI_API_KEY': llm_api_key(api_server),
    }
    log_httpie_command('POST', url, headers=headers, json_body=payload)
    response = requests.post(url, json=payload, headers=headers, timeout=120)
    warnings = api_server.drain_warnings()
    assert not warnings, f"A2A server warnings/errors: {'; '.join(warnings)}"
    assert response.status_code == 200, response.text
    return response.json()


def _extract_a2a_json_payload(a2a_response: dict) -> dict:
    result = a2a_response.get('result') or {}
    message = result.get('message') or {}
    parts = message.get('parts') or []
    assert parts, a2a_response
    text = parts[0].get('text')
    assert isinstance(text, str) and text.strip(), a2a_response
    return json.loads(text)


def test_rest_document_lookup_smoke(api_server):
    api_server.reset_log_cursor()

    arxiv_meta = request(api_server, 'get', meta_path(ARXIV_IDENTIFIER))
    assert arxiv_meta.status_code == 200, arxiv_meta.text

    pubmed_markdown = request(
        api_server,
        'get',
        md_json_path(PUBMED_IDENTIFIER),
    )
    assert pubmed_markdown.status_code == 200, pubmed_markdown.text
    markdown = (pubmed_markdown.json() or {}).get('markdown') or ''
    assert isinstance(markdown, str) and markdown.strip()


@pytest.mark.anyio
async def test_mcp_query_and_markdown_smoke(api_server):
    api_server.reset_log_cursor()

    arxiv_result = await invoke_mcp_tool(
        api_server,
        'query_arxiv',
        {
            'query': 'cuda',
            'max_results': 2,
            'options': {
                'refine_query': False,
                'rerank': False,
                'refresh': False,
                'categories': ['cs.LG'],
            },
        },
    )
    if arxiv_result.isError:
        pytest.fail(extract_message(arxiv_result) or str(arxiv_result.content))
    documents = (arxiv_result.structuredContent or {}).get('documents') or []
    assert documents

    markdown_result = await invoke_mcp_tool(
        api_server,
        'get_document_markdown',
        {'identifier': ARXIV_IDENTIFIER},
    )
    if markdown_result.isError:
        pytest.fail(
            extract_message(markdown_result) or str(markdown_result.content)
        )
    markdown = (markdown_result.structuredContent or {}).get('markdown') or ''
    assert isinstance(markdown, str) and markdown.strip()


def test_a2a_policy_data_smoke(api_server, policy_sample):
    api_server.reset_log_cursor()
    topic = build_topic_from_content(policy_sample['content'])

    query_response = _post_a2a_data(
        api_server,
        'query_policy_ca_documents',
        {
            'topic': topic,
            'max_results': 2,
        },
    )
    query_payload = _extract_a2a_json_payload(query_response)
    documents = query_payload.get('documents') or []
    assert documents

    document_id = (documents[0].get('id') or '').strip()
    assert document_id.startswith('policy:us-ca:')

    meta_response = _post_a2a_data(
        api_server,
        'get_document_meta',
        {'id': document_id},
    )
    meta_payload = _extract_a2a_json_payload(meta_response)
    metadata = meta_payload.get('metadata') or {}
    assert metadata.get('id') == document_id
