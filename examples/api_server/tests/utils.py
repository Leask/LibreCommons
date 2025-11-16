import requests
import pytest
from urllib.parse import quote
from tests.conftest import log_httpie_command

# --- MCP Imports ---
import uuid
from datetime import timedelta
from mcp.client.streamable_http import MCP_SESSION_ID, streamablehttp_client
from mcp.client.session import ClientSession


API_ROOT = "/api"
MCP_PATH = "/mcp"

def api_path(path: str) -> str:
    if not path.startswith("/"):
        path = f"/{path}"
    return f"{API_ROOT}{path}"

def root_path(path: str) -> str:
    if not path.startswith("/"):
        path = f"/{path}"
    return path

def encode_identifier(identifier: str) -> str:
    return quote(identifier, safe=":")

def meta_path(identifier: str) -> str:
    return api_path(f"/meta/{encode_identifier(identifier)}")

def md_plain_path(identifier: str) -> str:
    return api_path(f"/markdown/plain/{encode_identifier(identifier)}")

def md_json_path(identifier: str) -> str:
    return api_path(f"/markdown/json/{encode_identifier(identifier)}")

def gemini_token(api_server) -> str:
    token = (
        api_server.env.get("GEMINI_TOKEN")
        or api_server.env.get("GEMINI_API_KEY")
        or ""
    ).strip()
    if not token:
        pytest.skip("No GEMINI_TOKEN or GEMINI_API_KEY configured for HTTP tests.")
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

async def invoke_mcp_tool(api_server, port_key: str, tool_keyword: str, arguments: dict):
    token = gemini_token(api_server)
    port = int(api_server.env[port_key])
    url = f"http://127.0.0.1:{port}{MCP_PATH}?gemini_token={token}"

    # Manually generate a standard UUID for the session ID
    manual_session_id = str(uuid.uuid4())

    async with streamablehttp_client(
        url,
        timeout=15,
        sse_read_timeout=20,
        headers={MCP_SESSION_ID: manual_session_id},
    ) as (read_stream, write_stream, get_session_id):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = await session.list_tools()
            tool = next((t for t in tools.tools if tool_keyword in t.name), None)
            assert tool is not None, f"Tool containing '{tool_keyword}' not found."
            
            # Use the manually generated session_id for logging
            session_id = manual_session_id
            
            preview_payload = {
                "jsonrpc": "2.0",
                "id": str(uuid.uuid4()),
                "method": "tools/call",
                "params": {
                    "name": tool.name,
                    "arguments": arguments,
                },
            }
            headers = {
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                MCP_SESSION_ID: session_id,
            }
            log_httpie_command("POST", url, headers=headers, json_body=preview_payload)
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
