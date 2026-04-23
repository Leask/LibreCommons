import json
import uuid

import pytest
import requests

from tests.api.conftest import log_httpie_command
from tests.api.utils import a2a_path, llm_api_key


pytestmark = pytest.mark.e2e


def _post_a2a_data(api_server, payload_data: dict) -> dict:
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
                    'data': payload_data,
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


def _extract_payload(a2a_response: dict) -> dict:
    result = a2a_response.get('result') or {}
    message = result.get('message') or {}
    parts = message.get('parts') or []
    assert parts, a2a_response
    text = parts[0].get('text')
    assert isinstance(text, str) and text.strip(), a2a_response
    return json.loads(text)


def test_a2a_rejects_structured_data_inputs(api_server):
    response = _post_a2a_data(
        api_server,
        {
            'method': 'get_document_meta',
            'params': {'id': 'policy:us-ca:00000000-0000-0000-0000-000000000000'},
        },
    )
    payload = _extract_payload(response)
    assert payload.get('error') == (
        'A2A structured data inputs are no longer supported. '
        'Use A2A text for agent conversations, or use REST/MCP for '
        'deterministic document and query operations.'
    )
