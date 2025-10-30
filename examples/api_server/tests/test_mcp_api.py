import pytest
from datetime import timedelta

from mcp.client.streamable_http import streamablehttp_client
from mcp.client.session import ClientSession


@pytest.fixture
def anyio_backend():
    return "asyncio"

MCP_PATH = "/mcp"


def _gemini_token(api_server) -> str:
    token = (
        api_server.env.get("GEMINI_TOKEN")
        or api_server.env.get("GEMINI_API_KEY")
        or ""
    ).strip()
    if not token:
        pytest.skip("No GEMINI_TOKEN or GEMINI_API_KEY configured for MCP tests.")
    return token


async def _invoke_mcp_tool(api_server, port_key: str, tool_keyword: str, arguments: dict):
    token = _gemini_token(api_server)
    port = int(api_server.env[port_key])
    url = f"http://127.0.0.1:{port}{MCP_PATH}?gemini_token={token}"
    async with streamablehttp_client(
        url, timeout=15, sse_read_timeout=20
    ) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = await session.list_tools()
            tool = next((t for t in tools.tools if tool_keyword in t.name), None)
            assert tool is not None, f"Tool containing '{tool_keyword}' not found."
            result = await session.call_tool(
                tool.name,
                arguments,
                read_timeout_seconds=timedelta(seconds=30),
            )
            return result


@pytest.mark.anyio
async def test_mcp_arxiv_query(api_server):
    api_server.reset_log_cursor()
    arguments = {
        "query": "cuda",
        "max_results": 2,
        "options": {
            "refine_query": False,
            "rerank": False,
            "refresh": True,
            "categories": ["cs.LG"],
        },
    }
    result = await _invoke_mcp_tool(
        api_server, "API_MCP_SERVER_PORT", "query_arxiv", arguments
    )
    assert not result.isError, f"MCP tool returned error: {result.content}"
    structured = result.structuredContent or {}
    papers = structured.get("papers")
    assert isinstance(papers, list) and papers, "No papers returned from MCP arXiv query."
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"


@pytest.mark.anyio
async def test_mcp_pubmed_query(api_server):
    api_server.reset_log_cursor()
    arguments = {
        "query": "GLP-1 receptor agonist",
        "max_results": 2,
        "options": {
            "refine_query": False,
            "rerank": False,
            "refresh": True,
            "categories": ["Diabetes"],
        },
    }
    result = await _invoke_mcp_tool(
        api_server, "API_PUBMED_MCP_SERVER_PORT", "query_pubmed", arguments
    )
    assert not result.isError, f"MCP tool returned error: {result.content}"
    structured = result.structuredContent or {}
    articles = structured.get("articles")
    assert isinstance(articles, list) and articles, "No articles returned from MCP PubMed query."
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"
