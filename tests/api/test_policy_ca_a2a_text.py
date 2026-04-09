import uuid

import pytest
import requests
from a2a.utils.constants import DEFAULT_RPC_URL
from requests.exceptions import ReadTimeout

from tests.api.conftest import log_httpie_command
from tests.api.policy_ca_data import get_policy_ca_sample
from tests.api.utils import gemini_token


A2A_RPC_PATH = DEFAULT_RPC_URL


@pytest.fixture(scope='module')
def policy_sample() -> dict:
    return get_policy_ca_sample()


def _post_a2a_text(api_server, query_text: str) -> dict:
    port = int(api_server.env['API_A2A_SERVER_PORT'])
    url = f'http://127.0.0.1:{port}{A2A_RPC_PATH}'
    payload = {
        'jsonrpc': '2.0',
        'id': str(uuid.uuid4()),
        'method': 'message/send',
        'params': {
            'message': {
                'message_id': str(uuid.uuid4()),
                'context_id': str(uuid.uuid4()),
                'role': 'user',
                'parts': [{'kind': 'text', 'text': query_text}],
            },
            'configuration': {
                'blocking': True,
                'acceptedOutputModes': ['text/plain'],
            },
        },
    }
    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'GEMINI_API_KEY': gemini_token(api_server),
    }
    log_httpie_command('POST', url, headers=headers, json_body=payload)
    attempts = 2
    response = None
    last_error = None
    for _ in range(attempts):
        try:
            response = requests.post(
                url,
                json=payload,
                headers=headers,
                timeout=(15, 180),
            )
            break
        except ReadTimeout as exc:
            last_error = exc
    if response is None:
        raise AssertionError(
            f'A2A text request timed out after {attempts} attempts: {last_error}'
        )
    warnings = api_server.drain_warnings()
    assert not warnings, f"A2A server warnings/errors: {'; '.join(warnings)}"
    assert response.status_code == 200, response.text
    return response.json()


def _extract_a2a_text(a2a_response: dict) -> str:
    result = a2a_response.get('result') or {}
    assert result.get('kind') == 'message', a2a_response
    parts = result.get('parts') or []
    assert parts, a2a_response
    text = parts[0].get('text')
    assert isinstance(text, str)
    return text


def test_policy_ca_a2a_text_query_returns_policy_identifier(api_server, policy_sample):
    api_server.reset_log_cursor()
    document_id = f"policy_ca:doc_text_id:{policy_sample['doc_text_id']}"
    title_hint = (policy_sample.get('doc_title') or '').strip()
    title_probe = title_hint[:24] if title_hint else None
    response = _post_a2a_text(
        api_server,
        (
            f'For document {document_id}, fetch metadata and return its title '
            'and unified ID in one short answer.'
        ),
    )
    text = _extract_a2a_text(response).strip()
    assert text, response
    assert document_id in text, text
    if title_probe:
        assert title_probe.lower() in text.lower(), text
