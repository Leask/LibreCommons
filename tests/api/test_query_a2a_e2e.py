import uuid

import pytest

from tests.api.query_e2e_helpers import post_a2a_message


pytestmark = [pytest.mark.e2e, pytest.mark.full_flow]


def test_arxiv_a2a_message_send(api_server):
    api_server.reset_log_cursor()
    response = post_a2a_message(
        api_server,
        'Summarize recent CUDA research topics.',
    )
    result = response.get('result') or {}
    message = result.get('message') or {}
    parts = message.get('parts') or []
    assert parts and isinstance(parts[0].get('text'), str)


def test_pubmed_a2a_message_send(api_server):
    api_server.reset_log_cursor()
    response = post_a2a_message(
        api_server,
        'Any new findings about GLP-1 receptor agonists?',
    )
    result = response.get('result') or {}
    message = result.get('message') or {}
    parts = message.get('parts') or []
    assert parts and isinstance(parts[0].get('text'), str)


def test_a2a_message_send_includes_context_and_task_ids(api_server):
    api_server.reset_log_cursor()
    context_id = str(uuid.uuid4())
    response = post_a2a_message(
        api_server,
        'Summarize recent CUDA research topics.',
        context_id=context_id,
    )
    result = response.get('result') or {}
    message = result.get('message') or {}
    assert message.get('contextId') == context_id
    assert isinstance(message.get('taskId'), str) and message.get('taskId')
