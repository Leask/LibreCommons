import copy
import uuid
import pytest
import requests
from datetime import timedelta
from a2a.utils.constants import DEFAULT_RPC_URL

from tests.api.conftest import log_httpie_command, full_refresh_enabled
from tests.api.utils import (
    api_path,
    extract_message,
    gemini_token,
    invoke_mcp_tool,
    request,
)


# --- Constants & Payloads ---

BASE_ARXIV_QUERY_PAYLOAD = {
    "max_results": 20,
    "options": {
        "bm25_weight": 0.1,
        "refine_query": True,
        "refresh": False,
        "rerank": True,
        "search_type": "all",
        "vector_weight": 0.9,
        "categories": ["cs.LG"],
        "date_range_start": 202405,
        "date_range_end": 202505,
    },
    "query": "cuda",
}

BASE_PUBMED_QUERY_PAYLOAD = {
    "max_results": 10,
    "options": {
        "refine_query": True,
        "rerank": True,
        "refresh": False,
        "title_bm25_weight": 0.2,
        "abstract_bm25_weight": 0.1,
        "introduction_bm25_weight": 0.1,
        "abstract_vector_weight": 0.2,
        "introduction_vector_weight": 0.2,
        "reference_weight": 0.1,
        "date_weight": 0.1,
        "categories": ["Diabetes"],
        "date_range_start": 201901,
        "date_range_end": 202412,
    },
    "query": "latest GLP-1 receptor agonist studies",
}

A2A_RPC_PATH = DEFAULT_RPC_URL
MCP_PATH = "/mcp"

# --- Helpers ---

def _build_arxiv_payload():
    payload = copy.deepcopy(BASE_ARXIV_QUERY_PAYLOAD)
    payload["options"]["refresh"] = full_refresh_enabled()
    return payload


def _build_arxiv_no_filter_bm25_payload():
    return {
        "max_results": 3,
        "options": {
            "refine_query": False,
            "rerank": False,
            "refresh": full_refresh_enabled(),
            "title_bm25_weight": 0.2,
            "abstract_bm25_weight": 0.1,
            "introduction_bm25_weight": 0.0,
            "abstract_vector_weight": 0.0,
            "introduction_vector_weight": 0.0,
            "reference_weight": 0.1,
            "date_weight": 0.1,
        },
        "query": "cuda",
    }


def _build_arxiv_no_filter_vector_payload():
    return {
        "max_results": 3,
        "options": {
            "refine_query": False,
            "rerank": False,
            "refresh": full_refresh_enabled(),
            "title_bm25_weight": 0.0,
            "abstract_bm25_weight": 0.0,
            "introduction_bm25_weight": 0.0,
            "abstract_vector_weight": 0.2,
            "introduction_vector_weight": 0.0,
            "reference_weight": 0.1,
            "date_weight": 0.1,
        },
        "query": "cuda",
    }


def _build_pubmed_payload():
    payload = copy.deepcopy(BASE_PUBMED_QUERY_PAYLOAD)
    payload["options"]["refresh"] = full_refresh_enabled()
    return payload

# --- Fixtures ---

@pytest.fixture(scope="session")
def arxiv_data(api_server):
    token = gemini_token(api_server)
    response = request(
        api_server,
        "post",
        api_path("/query/arxiv"),
        params={"gemini_token": token},
        json=_build_arxiv_payload(),
    )
    assert response.status_code == 200, response.text
    data = response.json()
    documents = data.get("documents") or []
    if not documents:
        pytest.skip("arXiv query returned no documents; cannot run downstream tests.")
    return data


@pytest.fixture(scope="session")
def pubmed_data(api_server):
    token = gemini_token(api_server)
    response = request(
        api_server,
        "post",
        api_path("/query/pubmed"),
        params={"gemini_token": token},
        json=_build_pubmed_payload(),
    )
    assert response.status_code == 200, response.text
    data = response.json()
    documents = data.get("documents") or []
    if not documents:
        pytest.skip("PubMed query returned no documents; cannot run downstream tests.")
    return data

@pytest.fixture
def anyio_backend():
    return "asyncio"

# --- A2A Helpers ---

def _post_a2a_message(
    api_server,
    port_key: str,
    query_text: str,
    *,
    context_id: str | None = None,
) -> dict:
    port = int(api_server.env[port_key])
    url = f"http://127.0.0.1:{port}{A2A_RPC_PATH}"
    if context_id is None:
        context_id = str(uuid.uuid4())
    payload = {
        "jsonrpc": "2.0",
        "id": str(uuid.uuid4()),
        "method": "message/send",
        "params": {
            "message": {
                "message_id": str(uuid.uuid4()),
                "context_id": context_id,
                "role": "user",
                "parts": [{"kind": "text", "text": query_text}],
            },
            "configuration": {
                "blocking": True,
                "acceptedOutputModes": ["text/plain"],
            },
        },
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "GEMINI_API_KEY": gemini_token(api_server),
    }
    log_httpie_command("POST", url, headers=headers, json_body=payload)
    response = requests.post(url, json=payload, headers=headers, timeout=120)
    warnings = api_server.drain_warnings()
    assert not warnings, f"A2A server warnings/errors: {'; '.join(warnings)}"
    assert response.status_code == 200, response.text
    return response.json()

# --- REST Query Tests ---

def test_arxiv_query(arxiv_data):
    documents = arxiv_data.get("documents") or []
    assert documents, "arXiv response contained no documents."
    first_paper = documents[0]
    assert first_paper["id"].startswith("arxiv:")
    assert isinstance(first_paper.get("url_source"), str)
    assert isinstance(first_paper.get("url_markdown"), str)
    extended = first_paper.get("extended") or {}
    assert isinstance(extended, dict) and extended.get("hash")


def test_arxiv_query_without_filters_bm25_only(api_server):
    api_server.reset_log_cursor()
    token = gemini_token(api_server)
    response = request(
        api_server,
        "post",
        api_path("/query/arxiv"),
        params={"gemini_token": token},
        json=_build_arxiv_no_filter_bm25_payload(),
    )
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"
    assert response.status_code == 200, response.text
    documents = response.json().get("documents") or []
    assert documents, "No documents returned from no-filter BM25 arXiv query."


def test_arxiv_query_without_filters_vector_only(api_server):
    api_server.reset_log_cursor()
    token = gemini_token(api_server)
    response = request(
        api_server,
        "post",
        api_path("/query/arxiv"),
        params={"gemini_token": token},
        json=_build_arxiv_no_filter_vector_payload(),
    )
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"
    assert response.status_code == 200, response.text
    documents = response.json().get("documents") or []
    assert documents, "No documents returned from no-filter vector arXiv query."


def test_pubmed_query(pubmed_data):
    documents = pubmed_data.get("documents") or []
    assert documents, "PubMed response contained no documents."
    first_article = documents[0]
    assert first_article["id"].startswith("pubmed:")
    assert isinstance(first_article.get("url_source"), str)
    assert isinstance(first_article.get("url_markdown"), str)
    extended = first_article.get("extended") or {}
    assert isinstance(extended, dict)
    assert extended.get("pmid") or extended.get("pmcid")

# --- MCP Query Tests ---

@pytest.mark.anyio
async def test_mcp_arxiv_query(api_server):
    api_server.reset_log_cursor()
    arguments = {
        "query": "cuda",
        "max_results": 2,
        "options": {
            "refine_query": False,
            "rerank": False,
            "refresh": full_refresh_enabled(),
            "categories": ["cs.LG"],
        },
    }
    result = await invoke_mcp_tool(
        api_server, "API_MCP_SERVER_PORT", "query_arxiv", arguments
    )
    if result.isError:
        message = extract_message(result)
        if "quota" in message.lower():
            pytest.skip(message or "Quota exceeded")
        pytest.fail(f"MCP tool returned error: {message or result.content}")
    structured = result.structuredContent or {}
    documents = structured.get("documents")
    assert isinstance(documents, list) and documents, "No documents returned from MCP arXiv query."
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
            "refresh": full_refresh_enabled(),
            "categories": ["Diabetes"],
        },
    }
    result = await invoke_mcp_tool(
        api_server, "API_MCP_SERVER_PORT", "query_pubmed", arguments
    )
    if result.isError:
        message = extract_message(result)
        if "quota" in message.lower():
            pytest.skip(message or "Quota exceeded")
        pytest.fail(f"MCP tool returned error: {message or result.content}")
    structured = result.structuredContent or {}
    documents = structured.get("documents")
    assert isinstance(documents, list) and documents, "No documents returned from MCP PubMed query."
    warnings = api_server.drain_warnings()
    assert not warnings, f"Server emitted warnings/errors: {'; '.join(warnings)}"

# --- A2A Tests ---

def test_arxiv_a2a_message_send(api_server):
    api_server.reset_log_cursor()
    response = _post_a2a_message(
        api_server,
        "API_A2A_SERVER_PORT",
        "Summarize recent CUDA research topics.",
    )
    result = response.get("result")
    assert result and result.get("kind") == "message"
    parts = result.get("parts") or []
    assert parts and isinstance(parts[0].get("text"), str)


def test_pubmed_a2a_message_send(api_server):
    api_server.reset_log_cursor()
    response = _post_a2a_message(
        api_server,
        "API_A2A_SERVER_PORT",
        "Any new findings about GLP-1 receptor agonists?",
    )
    result = response.get("result")
    assert result and result.get("kind") == "message"
    parts = result.get("parts") or []
    assert parts and isinstance(parts[0].get("text"), str)


def test_a2a_message_send_includes_context_and_task_ids(api_server):
    api_server.reset_log_cursor()
    context_id = str(uuid.uuid4())
    response = _post_a2a_message(
        api_server,
        "API_A2A_SERVER_PORT",
        "Summarize recent CUDA research topics.",
        context_id=context_id,
    )
    result = response.get("result")
    assert result and result.get("kind") == "message"
    assert result.get("contextId") == context_id
    assert isinstance(result.get("taskId"), str) and result.get("taskId")
