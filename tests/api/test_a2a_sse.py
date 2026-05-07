from types import SimpleNamespace
from unittest.mock import Mock

import asyncio
import pytest
from a2a.server.context import ServerCallContext
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, TaskState
from sse_starlette.sse import EventSourceResponse

from api.agent import A2AHttpApplication, IICAgentExecutor
from api.agent import _resolve_sse_ping_interval_seconds
from lib.llm import ChatProgressEvent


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


class _FakeEventQueue:
    def __init__(self) -> None:
        self.events = []

    async def enqueue_event(self, event):
        self.events.append(event)


def _part_text(part) -> str:
    return getattr(part, 'text', '')


def test_a2a_streaming_answer_uses_artifact_not_status():
    async def invoke(_context):
        yield 'hello '
        yield 'world'

    executor = IICAgentExecutor()
    executor.agent.invoke = invoke
    queue = _FakeEventQueue()

    asyncio.run(
        executor.execute(
            SimpleNamespace(task_id='task-1', context_id='ctx-1'),
            queue,
        )
    )

    artifact_events = [
        event for event in queue.events
        if event.DESCRIPTOR.full_name.endswith('TaskArtifactUpdateEvent')
    ]
    status_events = [
        event for event in queue.events
        if event.DESCRIPTOR.full_name.endswith('TaskStatusUpdateEvent')
    ]

    assert len(artifact_events) == 2
    assert artifact_events[0].artifact.artifact_id == 'answer'
    assert _part_text(artifact_events[0].artifact.parts[0]) == 'hello '
    assert artifact_events[0].append is False
    assert artifact_events[0].last_chunk is False
    assert _part_text(artifact_events[1].artifact.parts[0]) == 'world'
    assert artifact_events[1].append is True
    assert artifact_events[1].last_chunk is True

    assert len(status_events) == 1
    assert status_events[0].status.state == TaskState.TASK_STATE_COMPLETED
    assert not status_events[0].status.HasField('message')


def test_a2a_streaming_tool_progress_uses_data_artifact():
    async def invoke(_context):
        yield ChatProgressEvent(
            text='Running PubMed search.',
            kind='tool_call',
            payload={
                'tool': 'query_pubmed_tool',
                'status': 'running',
                'call_id': 'call-1',
                'input': {'topic': ['microglia']},
            },
        )

    executor = IICAgentExecutor()
    executor.agent.invoke = invoke
    queue = _FakeEventQueue()

    asyncio.run(
        executor.execute(
            SimpleNamespace(task_id='task-1', context_id='ctx-1'),
            queue,
        )
    )

    artifact_events = [
        event for event in queue.events
        if event.DESCRIPTOR.full_name.endswith('TaskArtifactUpdateEvent')
    ]
    assert len(artifact_events) == 1
    event = artifact_events[0]
    assert event.artifact.artifact_id == 'tool-call-1'
    assert event.artifact.name == 'tool'
    data = event.artifact.parts[0].data.struct_value.fields
    assert data['tool'].string_value == 'query_pubmed_tool'
    assert data['status'].string_value == 'running'
    assert data['input'].struct_value.fields['topic'].list_value.values[
        0
    ].string_value == 'microglia'


def test_a2a_streaming_reasoning_uses_status_message():
    async def invoke(_context):
        yield ChatProgressEvent(
            text='Reasoning about the request.',
            kind='reasoning',
            payload={'status': 'running'},
        )
        yield ChatProgressEvent(
            text='Finished reasoning.',
            kind='reasoning',
            payload={'status': 'completed'},
        )

    executor = IICAgentExecutor()
    executor.agent.invoke = invoke
    queue = _FakeEventQueue()

    asyncio.run(
        executor.execute(
            SimpleNamespace(task_id='task-1', context_id='ctx-1'),
            queue,
        )
    )

    artifact_events = [
        event for event in queue.events
        if event.DESCRIPTOR.full_name.endswith('TaskArtifactUpdateEvent')
    ]
    status_events = [
        event for event in queue.events
        if event.DESCRIPTOR.full_name.endswith('TaskStatusUpdateEvent')
    ]

    assert artifact_events == []
    assert [
        event.status.message.parts[0].text
        for event in status_events[:-1]
    ] == [
        'Reasoning about the request.',
        'Finished reasoning.',
    ]
    assert status_events[-1].status.state == TaskState.TASK_STATE_COMPLETED
    assert not status_events[-1].status.HasField('message')
