import pytest

from tests.api.conftest import full_refresh_enabled
from tests.api.utils import extract_message, invoke_mcp_tool


pytestmark = [pytest.mark.e2e, pytest.mark.full_flow]


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_mcp_arxiv_query(api_server):
    api_server.reset_log_cursor()
    arguments = {
        'query': 'cuda',
        'max_results': 2,
        'options': {
            'refine_query': False,
            'rerank': False,
            'refresh': full_refresh_enabled(),
            'categories': ['cs.LG'],
        },
    }
    result = await invoke_mcp_tool(api_server, 'query_arxiv', arguments)
    if result.isError:
        message = extract_message(result)
        if 'quota' in message.lower():
            pytest.skip(message or 'Quota exceeded')
        pytest.fail(f'MCP tool returned error: {message or result.content}')
    structured = result.structuredContent or {}
    documents = structured.get('documents')
    assert isinstance(documents, list) and documents
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"


@pytest.mark.anyio
async def test_mcp_pubmed_query(api_server):
    api_server.reset_log_cursor()
    arguments = {
        'query': 'GLP-1 receptor agonist',
        'max_results': 2,
        'options': {
            'refine_query': False,
            'rerank': False,
            'refresh': full_refresh_enabled(),
            'categories': ['Diabetes'],
        },
    }
    result = await invoke_mcp_tool(api_server, 'query_pubmed', arguments)
    if result.isError:
        message = extract_message(result)
        if 'quota' in message.lower():
            pytest.skip(message or 'Quota exceeded')
        pytest.fail(f'MCP tool returned error: {message or result.content}')
    structured = result.structuredContent or {}
    documents = structured.get('documents')
    assert isinstance(documents, list) and documents
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"
