import uuid
from datetime import timedelta
from urllib.parse import quote

import httpx
import pytest
import requests
from a2a.utils.constants import DEFAULT_RPC_URL
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from tests.api.conftest import log_httpie_command


API_ROOT = "/api"
MCP_PATH = "/mcp"
A2A_PATH_PREFIX = "/a2a"

def api_path(path: str) -> str:
    if not path.startswith("/"):
        path = f"/{path}"
    return f"{API_ROOT}{path}"

def root_path(path: str) -> str:
    if not path.startswith("/"):
        path = f"/{path}"
    return path

def a2a_path(path: str = DEFAULT_RPC_URL) -> str:
    if not path.startswith("/"):
        path = f"/{path}"
    if path == "/":
        return f"{A2A_PATH_PREFIX}/"
    return f"{A2A_PATH_PREFIX}{path}"

def encode_identifier(identifier: str) -> str:
    return quote(identifier, safe=":")

def meta_path(identifier: str) -> str:
    return api_path(f"/meta/{encode_identifier(identifier)}")

def md_plain_path(identifier: str) -> str:
    return api_path(f"/markdown/plain/{encode_identifier(identifier)}")

def md_json_path(identifier: str) -> str:
    return api_path(f"/markdown/json/{encode_identifier(identifier)}")

def llm_api_key(api_server) -> str:
    token = (
        api_server.env.get("AZURE_OPENAI_API_KEY")
        or api_server.env.get("OPENAI_API_KEY")
        or ""
    ).strip()
    if not token:
        pytest.skip(
            'No AZURE_OPENAI_API_KEY or OPENAI_API_KEY configured '
            'for HTTP tests.'
        )
    return token

def request(api_server, method: str, path: str, **kwargs) -> requests.Response:
    method_upper = method.upper()
    url = f"http://127.0.0.1:{api_server.port}{path}"
    params = kwargs.get("params")
    prepared = requests.Request(method_upper, url, params=params).prepare()
    json_body = kwargs.get("json")
    headers = {}
    if json_body is not None:
        headers["Content-Type"] = "application/json"
    log_httpie_command(
        method_upper,
        prepared.url,
        headers=headers or None,
        json_body=json_body,
    )
    response = requests.request(method_upper, url, timeout=120, **kwargs)
    if response.status_code == 429:
        pytest.skip(f"Quota exceeded: {response.text}")
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors:\n" + "\n".join(warnings)
    return response


# --- MCP Helpers ---

async def invoke_mcp_tool(api_server, tool_keyword: str, arguments: dict):
    token = llm_api_key(api_server)
    url = f"http://127.0.0.1:{api_server.port}{MCP_PATH}?llm_api_key={token}"

    # Log the command before connection to ensure it's printed even on failure
    preview_payload = {
        "jsonrpc": "2.0",
        "id": str(uuid.uuid4()),
        "method": "tools/call",
        "params": {
            "name": tool_keyword,
            "arguments": arguments,
        },
    }
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    log_httpie_command("POST", url, headers=headers, json_body=preview_payload)

    timeout = httpx.Timeout(15.0, read=20.0)
    async with httpx.AsyncClient(
        headers=headers,
        timeout=timeout,
        follow_redirects=True,
    ) as http_client:
        async with streamable_http_client(
            url,
            http_client=http_client,
        ) as (read_stream, write_stream, get_session_id):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools = await session.list_tools()
                tool = next(
                    (t for t in tools.tools if tool_keyword in t.name),
                    None,
                )
                assert tool is not None, (
                    f"Tool containing '{tool_keyword}' not found."
                )

                result = await session.call_tool(
                    tool.name,
                    arguments,
                    read_timeout_seconds=timedelta(seconds=30),
                )
                return result


def extract_message(result) -> str:
    texts = []
    for part in result.content or []:
        text = getattr(part, "text", None)
        if text:
            texts.append(text)
    return " ".join(texts)
