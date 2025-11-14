import uuid

import pytest
import requests
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH, DEFAULT_RPC_URL

from tests.conftest import log_httpie_command

A2A_RPC_PATH = DEFAULT_RPC_URL
A2A_AGENT_CARD_PATH = AGENT_CARD_WELL_KNOWN_PATH


def _gemini_token(api_server) -> str:
    token = (
        api_server.env.get("GEMINI_API_KEY")
        or api_server.env.get("GEMINI_TOKEN")
        or ""
    ).strip()
    if not token:
        pytest.skip("No GEMINI_API_KEY or GEMINI_TOKEN configured for A2A tests.")
    return token


def _post_a2a_message(api_server, port_key: str, query_text: str) -> dict:
    port = int(api_server.env[port_key])
    url = f"http://127.0.0.1:{port}{A2A_RPC_PATH}"
    payload = {
        "jsonrpc": "2.0",
        "id": str(uuid.uuid4()),
        "method": "message/send",
        "params": {
            "message": {
                "message_id": str(uuid.uuid4()),
                "context_id": str(uuid.uuid4()),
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
        "GEMINI_API_KEY": _gemini_token(api_server),
    }
    log_httpie_command("POST", url, headers=headers, json_body=payload)
    response = requests.post(url, json=payload, headers=headers, timeout=120)
    warnings = api_server.drain_warnings()
    assert not warnings, f"A2A server warnings/errors: {'; '.join(warnings)}"
    assert response.status_code == 200, response.text
    return response.json()


def _get_agent_card(api_server, port_key: str) -> dict:
    port = int(api_server.env[port_key])
    url = f"http://127.0.0.1:{port}{A2A_AGENT_CARD_PATH}"
    headers = {"Accept": "application/json"}
    log_httpie_command("GET", url, headers=headers)
    response = requests.get(url, headers=headers, timeout=30)
    warnings = api_server.drain_warnings()
    assert not warnings, f"A2A server warnings/errors: {'; '.join(warnings)}"
    assert response.status_code == 200, response.text
    return response.json()


def test_arxiv_a2a_agent_card(api_server):
    api_server.reset_log_cursor()
    card = _get_agent_card(api_server, "API_A2A_SERVER_PORT")
    assert "arxiv" in card["name"].lower()
    assert card.get("capabilities", {}).get("streaming") is True


def test_pubmed_a2a_agent_card(api_server):
    api_server.reset_log_cursor()
    card = _get_agent_card(api_server, "API_A2A_SERVER_PORT")
    assert "pubmed" in (card.get("description") or "").lower() or "pubmed" in card["name"].lower()
    assert card.get("capabilities", {}).get("streaming") is True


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
