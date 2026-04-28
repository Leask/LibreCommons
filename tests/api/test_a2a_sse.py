from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from a2a.server.context import ServerCallContext
from a2a.types import AgentCapabilities, AgentCard, AgentInterface
from sse_starlette.sse import EventSourceResponse

from api.agent import A2AHttpApplication
from api.agent import _resolve_sse_ping_interval_seconds


pytestmark = pytest.mark.unit


def _build_agent_card() -> AgentCard:
    card = AgentCard(
        name='test-agent',
        description='test agent',
        version='1.0.0',
        default_input_modes=['text/plain'],
        default_output_modes=['text/plain'],
        capabilities=AgentCapabilities(streaming=True),
        skills=[],
    )
    card.supported_interfaces.extend([
        AgentInterface(
            protocol_binding='JSONRPC',
            protocol_version='1.0',
            url='http://127.0.0.1:8081/api/a2a/',
        )
    ])
    return card


def _build_app() -> A2AHttpApplication:
    return A2AHttpApplication(
        agent_card=_build_agent_card(),
        http_handler=Mock(),
    )


async def _single_item_stream():
    yield SimpleNamespace(
        root=SimpleNamespace(
            model_dump_json=lambda exclude_none=True: '{"ok": true}',
        )
    )


def test_a2a_stream_response_sets_explicit_ping(monkeypatch):
    monkeypatch.setenv('A2A_SSE_PING_INTERVAL_SECONDS', '9')

    app = _build_app()
    response = app._create_response(ServerCallContext(), _single_item_stream())

    assert isinstance(response, EventSourceResponse)
    assert response.ping_interval == 9
    ping_message = response.ping_message_factory()
    assert ping_message.comment is not None
    assert ping_message.comment.startswith('a2a-ping ')


def test_a2a_ping_interval_falls_back_on_invalid_env(monkeypatch):
    monkeypatch.setenv('A2A_SSE_PING_INTERVAL_SECONDS', 'invalid')

    assert _resolve_sse_ping_interval_seconds() == 15
