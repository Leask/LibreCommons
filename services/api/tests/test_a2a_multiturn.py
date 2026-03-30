import re
import uuid

import requests
from a2a.utils.constants import DEFAULT_RPC_URL

from tests.utils import gemini_token, request


A2A_RPC_PATH = DEFAULT_RPC_URL
KNOWN_ARXIV_ID = 'arxiv:paper_id:2512.01863'
KNOWN_ARXIV_SOURCE_URL = 'https://arxiv.org/abs/2512.01863'


def _post_a2a_text(api_server, context_id: str, query_text: str) -> dict:
    port = int(api_server.env['API_A2A_SERVER_PORT'])
    url = f'http://127.0.0.1:{port}{A2A_RPC_PATH}'
    payload = {
        'jsonrpc': '2.0',
        'id': str(uuid.uuid4()),
        'method': 'message/send',
        'params': {
            'message': {
                'message_id': str(uuid.uuid4()),
                'context_id': context_id,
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
    response = requests.post(url, json=payload, headers=headers, timeout=(15, 180))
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
    assert isinstance(text, str), a2a_response
    return text.strip()


def test_a2a_multiturn_preserves_context_and_tools(api_server):
    api_server.reset_log_cursor()
    context_id = str(uuid.uuid4())

    turn_1 = _post_a2a_text(
        api_server,
        context_id,
        (
            f'For document {KNOWN_ARXIV_ID}, fetch metadata and reply using '
            'exactly two lines: TITLE=<title> and ID=<unified id>.'
        ),
    )
    turn_1_text = _extract_a2a_text(turn_1)
    assert 'TITLE=' in turn_1_text, turn_1_text
    assert f'ID={KNOWN_ARXIV_ID}' in turn_1_text, turn_1_text

    turn_2 = _post_a2a_text(
        api_server,
        context_id,
        'What unified ID did I ask about in this conversation? '
        'Reply with only that ID.',
    )
    turn_2_text = _extract_a2a_text(turn_2)
    assert KNOWN_ARXIV_ID in turn_2_text, turn_2_text

    turn_3 = _post_a2a_text(
        api_server,
        context_id,
        f'For document {KNOWN_ARXIV_ID}, fetch metadata again and reply with '
        'only its source URL.',
    )
    turn_3_text = _extract_a2a_text(turn_3)
    assert KNOWN_ARXIV_SOURCE_URL in turn_3_text, turn_3_text

    session_response = request(
        api_server,
        'get',
        f'/api/session/{context_id}',
    )
    assert session_response.status_code == 200, session_response.text
    session_payload = session_response.json()
    history = session_payload.get('history') or []
    assert len(history) >= 3, session_payload

    last_user_messages = [row.get('user_message') or '' for row in history[-3:]]
    assert KNOWN_ARXIV_ID in last_user_messages[0], last_user_messages
    assert 'What unified ID did I ask about' in last_user_messages[1]
    assert KNOWN_ARXIV_ID in last_user_messages[2], last_user_messages

    last_agent_messages = [
        row.get('agent_message') or ''
        for row in history[-3:]
    ]
    assert f'ID={KNOWN_ARXIV_ID}' in last_agent_messages[0]
    assert KNOWN_ARXIV_ID in last_agent_messages[1]
    assert re.search(
        re.escape(KNOWN_ARXIV_SOURCE_URL),
        last_agent_messages[2],
    ), last_agent_messages[2]
