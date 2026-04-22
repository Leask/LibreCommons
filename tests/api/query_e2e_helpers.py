import copy
import uuid

import requests
from requests.exceptions import ReadTimeout

from tests.api.conftest import full_refresh_enabled, log_httpie_command
from tests.api.utils import a2a_path, llm_api_key


BASE_ARXIV_QUERY_PAYLOAD = {
    'max_results': 20,
    'options': {
        'refine_query': True,
        'refresh': False,
        'rerank': True,
        'categories': ['cs.LG'],
        'date_range_start': 202405,
        'date_range_end': 202505,
    },
    'query': 'cuda',
}

BASE_PUBMED_QUERY_PAYLOAD = {
    'max_results': 10,
    'options': {
        'refine_query': True,
        'rerank': True,
        'refresh': False,
        'categories': ['Diabetes'],
        'date_range_start': 201901,
        'date_range_end': 202412,
    },
    'query': 'latest GLP-1 receptor agonist studies',
}


def build_arxiv_payload() -> dict:
    payload = copy.deepcopy(BASE_ARXIV_QUERY_PAYLOAD)
    payload['options']['refresh'] = full_refresh_enabled()
    return payload


def build_arxiv_no_filter_payload() -> dict:
    return {
        'max_results': 3,
        'options': {
            'refine_query': False,
            'rerank': False,
            'refresh': full_refresh_enabled(),
        },
        'query': 'cuda',
    }


def build_pubmed_payload() -> dict:
    payload = copy.deepcopy(BASE_PUBMED_QUERY_PAYLOAD)
    payload['options']['refresh'] = full_refresh_enabled()
    return payload


def post_a2a_message(
    api_server,
    query_text: str,
    *,
    context_id: str | None = None,
) -> dict:
    url = f'http://127.0.0.1:{api_server.port}{a2a_path()}'
    if context_id is None:
        context_id = str(uuid.uuid4())
    payload = {
        'jsonrpc': '2.0',
        'id': str(uuid.uuid4()),
        'method': 'SendMessage',
        'params': {
            'message': {
                'message_id': str(uuid.uuid4()),
                'context_id': context_id,
                'role': 'ROLE_USER',
                'parts': [{'text': query_text}],
            },
            'configuration': {
                'returnImmediately': False,
                'acceptedOutputModes': ['text/plain'],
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
            'A2A query request timed out after '
            f'{attempts} attempts: {last_error}'
        )
    warnings = api_server.drain_warnings()
    assert not warnings, f"A2A server warnings/errors: {'; '.join(warnings)}"
    assert response.status_code == 200, response.text
    return response.json()
