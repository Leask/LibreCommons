import json
import os
import sys
import uuid

import requests

from a2a.utils.constants import DEFAULT_RPC_URL


KNOWN_ARXIV_ID = 'arxiv:paper_id:2512.01863'
DEFAULT_BASE_URL = os.getenv('A2A_TEST_BASE_URL', 'http://127.0.0.1:8083/')
RPC_URL = DEFAULT_BASE_URL.rstrip('/') + DEFAULT_RPC_URL
API_BASE_URL = os.getenv('API_TEST_BASE_URL', 'http://127.0.0.1:8081')
SESSION_URL = API_BASE_URL.rstrip('/') + '/api/session/{session_id}'


def resolve_token() -> str:
    token = (
        os.getenv('AZURE_OPENAI_API_KEY')
        or os.getenv('GEMINI_API_KEY')
        or ''
    ).strip()
    if not token:
        raise RuntimeError(
            'Set AZURE_OPENAI_API_KEY or GEMINI_API_KEY before running this '
            'script.'
        )
    return token


def post_message(context_id: str, text: str, token: str) -> dict:
    payload = {
        'jsonrpc': '2.0',
        'id': str(uuid.uuid4()),
        'method': 'message/send',
        'params': {
            'message': {
                'message_id': str(uuid.uuid4()),
                'context_id': context_id,
                'role': 'user',
                'parts': [{'kind': 'text', 'text': text}],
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
        'GEMINI_API_KEY': token,
    }
    response = requests.post(
        RPC_URL,
        json=payload,
        headers=headers,
        timeout=(15, 180),
    )
    response.raise_for_status()
    return response.json()


def extract_text(a2a_response: dict) -> str:
    result = a2a_response.get('result') or {}
    parts = result.get('parts') or []
    if not parts:
        raise RuntimeError(f'Unexpected A2A response: {a2a_response}')
    text = parts[0].get('text')
    if not isinstance(text, str):
        raise RuntimeError(f'Unexpected A2A response: {a2a_response}')
    return text.strip()


def get_session_history(context_id: str) -> dict:
    response = requests.get(
        SESSION_URL.format(session_id=context_id),
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def main() -> int:
    token = resolve_token()
    context_id = str(uuid.uuid4())

    turns = [
        f'For document {KNOWN_ARXIV_ID}, fetch metadata and reply using '
        'exactly two lines: TITLE=<title> and ID=<unified id>.',
        'What unified ID did I ask about in this conversation? Reply with '
        'only that ID.',
        f'For document {KNOWN_ARXIV_ID}, fetch metadata again and reply with '
        'only its source URL.',
    ]

    print(f'RPC URL: {RPC_URL}')
    print(f'Context ID: {context_id}')
    print()

    for index, prompt in enumerate(turns, start=1):
        print(f'--- Turn {index} user ---')
        print(prompt)
        response = post_message(context_id, prompt, token)
        text = extract_text(response)
        print(f'--- Turn {index} agent ---')
        print(text)
        print()

    history = get_session_history(context_id)
    print('--- Session history ---')
    print(json.dumps(history, indent=2, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
