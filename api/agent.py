import asyncio
import json
import logging
import os
import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from typing import Any, Optional

import lib.llm as shared_llm

from a2a.extensions.common import HTTP_EXTENSION_HEADER
from a2a.helpers import (
    new_task,
    new_text_artifact_update_event,
    new_text_message,
    new_text_status_update_event,
)
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.context import ServerCallContext
from a2a.server.events import EventQueue
from a2a.server.routes import create_agent_card_routes
from a2a.server.routes.jsonrpc_dispatcher import JsonRpcDispatcher
from a2a.types import (
    AgentCard,
    Artifact,
    Part,
    Role,
    SecurityRequirement,
    StringList,
    TaskArtifactUpdateEvent,
    TaskStatus,
    TaskStatusUpdateEvent,
    TaskState,
)
from google.protobuf.struct_pb2 import Value
from api.auth.llm import current_llm_api_key
from lib.llm import ChatProgressEvent, ChatResponseState, build_contents
from lib.prompts import build_main_agent_system_instruction
from lib.retrieval import MAX_AUTHORS_AND_ORGS, parse_request
from sse_starlette.event import ServerSentEvent
from sse_starlette.sse import EventSourceResponse
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from lib.tools import (
    expand_markdown_placeholders,
    fetch_markdown_by_id_for_analysis,
    fetch_markdown_by_id_for_view,
    get_current_time,
    get_knowledge_cutoff_date,
    get_meta_by_id,
    query_arxiv_tool,
    query_chunks_in_document,
    query_github_tool,
    query_policy_tool,
    query_pubmed_tool,
)
from .session import (
    add_chat_history_async,
    get_chat_history_async,
    get_or_create_session_async,
)

_DEFAULT_SSE_PING_INTERVAL_SECONDS = 15
_ANSWER_ARTIFACT_ID = 'answer'
logger = logging.getLogger(__name__)


def _resolve_sse_ping_interval_seconds() -> int:
    raw_value = os.getenv('A2A_SSE_PING_INTERVAL_SECONDS')
    if raw_value is None or raw_value == '':
        return _DEFAULT_SSE_PING_INTERVAL_SECONDS

    try:
        parsed = int(raw_value)
    except ValueError:
        logger.warning(
            'Invalid A2A_SSE_PING_INTERVAL_SECONDS value '
            f'{raw_value!r}; falling back to '
            f'{_DEFAULT_SSE_PING_INTERVAL_SECONDS}s.',
        )
        return _DEFAULT_SSE_PING_INTERVAL_SECONDS

    if parsed <= 0:
        logger.warning(
            'A2A_SSE_PING_INTERVAL_SECONDS must be positive; '
            f'got {parsed}. Falling back to '
            f'{_DEFAULT_SSE_PING_INTERVAL_SECONDS}s.',
        )
        return _DEFAULT_SSE_PING_INTERVAL_SECONDS

    return parsed


def _build_ping_message() -> ServerSentEvent:
    timestamp = datetime.now(timezone.utc).isoformat()
    return ServerSentEvent(comment=f'a2a-ping {timestamp}')

class ConfigurableJsonRpcDispatcher(JsonRpcDispatcher):
    def __init__(
        self,
        *args: Any,
        sse_ping_interval_seconds: int,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._sse_ping_interval_seconds = sse_ping_interval_seconds

    @property
    def sse_ping_interval_seconds(self) -> int:
        return self._sse_ping_interval_seconds

    def _create_response(
        self,
        context: ServerCallContext,
        handler_result: AsyncGenerator[Any] | dict[str, Any] | Any,
    ) -> Response:
        headers = {}
        extensions = getattr(context, 'requested_extensions', None)
        if extensions:
            headers[HTTP_EXTENSION_HEADER] = ', '.join(sorted(extensions))

        if isinstance(handler_result, AsyncGenerator):
            async def event_generator(
                stream: AsyncGenerator[Any],
            ) -> AsyncGenerator[dict[str, str]]:
                async for item in stream:
                    event = {'data': _serialize_a2a_payload(item)}
                    if isinstance(item, dict) and 'error' in item:
                        event['event'] = 'error'
                    yield event

            return EventSourceResponse(
                event_generator(handler_result),
                headers=headers,
                ping=self._sse_ping_interval_seconds,
                ping_message_factory=_build_ping_message,
            )

        if isinstance(handler_result, dict):
            return JSONResponse(handler_result, headers=headers)

        return JSONResponse(
            _serialize_a2a_payload_object(handler_result),
            headers=headers,
        )


def _serialize_a2a_payload(payload: Any) -> str:
    return json.dumps(_serialize_a2a_payload_object(payload))


def _serialize_a2a_payload_object(payload: Any) -> Any:
    if hasattr(payload, 'root') and hasattr(payload.root, 'model_dump_json'):
        return json.loads(payload.root.model_dump_json(exclude_none=True))
    if hasattr(payload, 'root') and hasattr(payload.root, 'model_dump'):
        return payload.root.model_dump(mode='json', exclude_none=True)
    if hasattr(payload, 'model_dump_json'):
        return json.loads(payload.model_dump_json(exclude_none=True))
    if hasattr(payload, 'model_dump'):
        return payload.model_dump(mode='json', exclude_none=True)
    return payload


def _protobuf_value(data: Any) -> Value:
    normalized = json.loads(json.dumps(data, ensure_ascii=False, default=str))
    value = Value()
    if isinstance(normalized, dict):
        value.struct_value.update(normalized)
    else:
        value.struct_value.update({'value': normalized})
    return value


def _new_data_artifact_update_event(
    *,
    task_id: str,
    context_id: str,
    name: str,
    artifact_id: str,
    data: dict[str, Any],
    append: bool = False,
    last_chunk: bool = False,
) -> TaskArtifactUpdateEvent:
    return TaskArtifactUpdateEvent(
        task_id=task_id,
        context_id=context_id,
        artifact=Artifact(
            artifact_id=artifact_id,
            name=name,
            parts=[Part(data=_protobuf_value(data))],
        ),
        append=append,
        last_chunk=last_chunk,
    )


class A2AHttpApplication:
    def __init__(self, *, agent_card: AgentCard, http_handler: Any) -> None:
        self.agent_card = agent_card
        self.http_handler = http_handler
        self._sse_ping_interval_seconds = (
            _resolve_sse_ping_interval_seconds()
        )

    @property
    def sse_ping_interval_seconds(self) -> int:
        return self._sse_ping_interval_seconds

    def _create_response(
        self,
        context: ServerCallContext,
        handler_result: AsyncGenerator[Any] | dict[str, Any] | Any,
    ) -> Response:
        dispatcher = ConfigurableJsonRpcDispatcher(
            request_handler=self.http_handler,
            sse_ping_interval_seconds=self._sse_ping_interval_seconds,
        )
        return dispatcher._create_response(
            context=context,
            handler_result=handler_result,
        )

    def build(
        self,
        *,
        rpc_url: str = '/',
        agent_card_url: str = '/.well-known/agent-card.json',
        **kwargs: Any,
    ) -> Starlette:
        dispatcher = ConfigurableJsonRpcDispatcher(
            request_handler=self.http_handler,
            sse_ping_interval_seconds=self._sse_ping_interval_seconds,
        )
        routes: list[Route] = []
        routes.extend(
            create_agent_card_routes(
                self.agent_card,
                card_url=agent_card_url,
            )
        )
        routes.append(
            Route(
                path=rpc_url,
                endpoint=dispatcher.handle_requests,
                methods=['POST'],
            )
        )
        return Starlette(routes=routes, **kwargs)


def build_security_requirement(
    scheme_name: str,
    scopes: list[str] | None = None,
) -> SecurityRequirement:
    requirement = SecurityRequirement()
    string_list = StringList()
    string_list.list.extend(scopes or [])
    requirement.schemes[scheme_name].CopyFrom(string_list)
    return requirement


def _resolve_llm_api_key(llm_api_key: Optional[str]) -> Optional[str]:
    normalized_token = llm_api_key.strip() if llm_api_key else None
    if normalized_token:
        return normalized_token
    return current_llm_api_key.get()


def _normalize_session_id(session_id: Optional[str]) -> str:
    return session_id or str(uuid.uuid4())


async def _prepare_request(
    session_id: Optional[str],
    message: str,
) -> tuple[str, list[Any]]:
    normalized_session_id = _normalize_session_id(session_id)
    session = await get_or_create_session_async(normalized_session_id)
    if not session:
        raise RuntimeError('Unable to get or create session')

    history = await get_chat_history_async(normalized_session_id)
    contents = build_contents(history, message)
    return normalized_session_id, contents


async def send_text(
    session_id: Optional[str],
    message: str,
    system_instruction: Optional[str] = None,
    yield_thinking: bool = True,
    yield_tools: bool = False,
    *,
    llm_api_key: Optional[str] = None,
) -> str:
    chunks: list[str] = []
    try:
        async for chunk in send(
            session_id=session_id,
            message=message,
            system_instruction=system_instruction,
            yield_thinking=yield_thinking,
            yield_tools=yield_tools,
            llm_api_key=llm_api_key,
        ):
            if isinstance(chunk, ChatProgressEvent):
                continue
            chunks.append(chunk)
    except Exception as exc:
        logger.exception('Error in send_text: %s', exc)
        raise
    return ''.join(chunks)


async def send(
    session_id: Optional[str],
    message: str,
    system_instruction: Optional[str] = None,
    yield_thinking: bool = True,
    yield_tools: bool = False,
    *,
    llm_api_key: Optional[str] = None,
    template_expender=None,
    yield_progress_events: bool = False,
):
    normalized_session_id, contents = await _prepare_request(
        session_id,
        message,
    )
    state = ChatResponseState()
    resolved_llm_api_key = _resolve_llm_api_key(llm_api_key)

    try:
        async for chunk in shared_llm.stream_chat_response(
            contents,
            system_instruction=system_instruction,
            llm_api_key=resolved_llm_api_key,
            yield_thinking=yield_thinking,
            yield_tools=yield_tools,
            yield_progress_events=yield_progress_events,
            template_expender=template_expender,
            state=state,
        ):
            if (
                isinstance(chunk, ChatProgressEvent)
                and not yield_progress_events
            ):
                continue
            yield chunk
    except Exception as exc:
        logger.exception('Error in send: %s', exc)
        yield f'Error in agent: {exc}'

    shared_llm.log_usage('send', state.usage_metadata, normalized_session_id)
    if state.response_text:
        await add_chat_history_async(
            session_id=normalized_session_id,
            user_message=message,
            agent_message=state.response_text,
            token=state.total_token_count,
        )


async def get_system_instruction() -> str:
    return build_main_agent_system_instruction(
        max_authors_and_orgs=MAX_AUTHORS_AND_ORGS,
    )


def _unsupported_a2a_data_result() -> list[dict[str, Any]]:
    return [{
        'data': {
            'error': (
                'A2A structured data inputs are no longer supported. '
                'Use A2A text for agent conversations, or use REST/MCP for '
                'deterministic document and query operations.'
            ),
        },
        'kind': 'data',
    }]


class IICAgent:
    async def invoke(self, context: RequestContext):
        (
            input_text,
            input_data,
            is_streaming,
            session_id,
            llm_api_key,
        ) = parse_request(context)
        if input_data is not None:
            yield _unsupported_a2a_data_result()
            return
        if input_text is not None:
            if is_streaming:
                async for chunk in iter_text_stream(
                    input_text,
                    session_id,
                    llm_api_key=llm_api_key,
                ):
                    yield chunk
            else:
                result = await process_text_request(
                    input_text,
                    session_id,
                    llm_api_key=llm_api_key,
                )
                yield result
            return
        error_result = [{'data': {'error': 'No valid input data found'}, 'kind': 'data'}]
        yield error_result


class IICAgentExecutor(AgentExecutor):
    def __init__(self):
        self.agent = IICAgent()

    async def execute(
        self,
        context: RequestContext,
        event_queue: EventQueue,
    ) -> None:
        streamed = False
        buffered_payload = None
        task_id = context.task_id
        context_id = context.context_id
        accumulated_text = ''
        pending_answer_text: str | None = None
        answer_artifact_started = False

        async def ensure_task_started() -> None:
            nonlocal streamed
            if task_id is None:
                raise ValueError('Streaming execution requires a task_id')
            if context_id is None:
                raise ValueError(
                    'Streaming execution requires a context_id'
                )
            if streamed:
                return
            await event_queue.enqueue_event(
                new_task(
                    task_id=task_id,
                    context_id=context_id,
                    state=TaskState.TASK_STATE_WORKING,
                )
            )
            streamed = True

        async def flush_answer(*, last_chunk: bool = False) -> None:
            nonlocal pending_answer_text, answer_artifact_started
            if pending_answer_text is None:
                return
            await ensure_task_started()
            await event_queue.enqueue_event(
                new_text_artifact_update_event(
                    task_id=task_id,
                    context_id=context_id,
                    name='answer',
                    text=pending_answer_text,
                    append=answer_artifact_started,
                    last_chunk=last_chunk,
                    artifact_id=_ANSWER_ARTIFACT_ID,
                )
            )
            answer_artifact_started = True
            pending_answer_text = None

        async for chunk in self.agent.invoke(context):
            if isinstance(chunk, list):
                buffered_payload = chunk
                continue
            if chunk is None:
                continue
            if isinstance(chunk, ChatProgressEvent):
                await flush_answer(last_chunk=False)
                await ensure_task_started()
                if chunk.kind in {'tool_call', 'tool_result'}:
                    payload = dict(chunk.payload or {})
                    payload.setdefault('message', chunk.text)
                    call_id = str(payload.get('call_id') or uuid.uuid4())
                    await event_queue.enqueue_event(
                        _new_data_artifact_update_event(
                            task_id=task_id,
                            context_id=context_id,
                            name='tool',
                            artifact_id=f'tool-{call_id}',
                            data=payload,
                            append=chunk.kind == 'tool_result',
                            last_chunk=chunk.kind == 'tool_result',
                        )
                    )
                else:
                    progress_event = new_text_status_update_event(
                        task_id=task_id,
                        context_id=context_id,
                        state=TaskState.TASK_STATE_WORKING,
                        text=chunk.text,
                    )
                    progress_event.status.message.message_id = (
                        str(uuid.uuid4())
                    )
                    await event_queue.enqueue_event(progress_event)
                await asyncio.sleep(0)
                continue
            chunk_text = chunk if isinstance(chunk, str) else str(chunk)
            if not chunk_text:
                continue
            await flush_answer(last_chunk=False)
            await ensure_task_started()
            accumulated_text += chunk_text
            pending_answer_text = chunk_text
            await asyncio.sleep(0)
        if streamed:
            await flush_answer(last_chunk=True)
            final_event = TaskStatusUpdateEvent(
                task_id=task_id,
                context_id=context_id,
                status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED),
            )
            await event_queue.enqueue_event(final_event)
            return
        if buffered_payload is None:
            return
        text_segments = []
        for entry in buffered_payload:
            if isinstance(entry, dict):
                text_value = entry.get('text')
                if text_value:
                    text_segments.append(text_value)
                    continue
                data_value = entry.get('data')
                if data_value is not None:
                    text_segments.append(json.dumps(data_value))
                    continue
            elif isinstance(entry, str):
                text_segments.append(entry)
            else:
                text_segments.append(str(entry))

        combined_text = ''.join(text_segments)
        message = new_text_message(
            combined_text,
            context_id=context_id,
            task_id=task_id,
            role=Role.ROLE_AGENT,
        )
        await event_queue.enqueue_event(message)

    async def cancel(
        self,
        context: RequestContext,
        event_queue: EventQueue,
    ) -> None:
        del context, event_queue
        raise Exception('cancel not supported')


async def handle_llm_input(
    input_data: str,
    streaming: bool = False,
    session_id: Optional[str] = None,
    *,
    llm_api_key: Optional[str] = None,
):
    if streaming:
        return handle_llm_input_stream(
            input_data,
            session_id,
            llm_api_key=llm_api_key,
        )

    try:
        system_instruction = await get_system_instruction()
        text = await send_text(
            session_id,
            input_data,
            system_instruction,
            llm_api_key=llm_api_key,
        )
        if text:
            expanded_text = await expand_markdown_placeholders(text)
            return [{'text': expanded_text, 'kind': 'text'}]
        return [{'text': 'Something went wrong. Please try again.', 'kind': 'text'}]
    except Exception as exc:
        logger.exception('Error in handle_llm_input: %s', exc)
        return [{'text': f'Error: {str(exc)}', 'kind': 'text'}]


async def iter_llm_chunks(
    input_data: str,
    session_id: Optional[str] = None,
    *,
    llm_api_key: Optional[str] = None,
):
    system_instruction = await get_system_instruction()
    async for chunk in send(
        session_id,
        input_data,
        system_instruction,
        llm_api_key=llm_api_key,
        yield_progress_events=True,
        template_expender=expand_markdown_placeholders,
    ):
        if chunk:
            yield chunk


async def handle_llm_input_stream(
    input_data: str,
    session_id: Optional[str] = None,
    *,
    llm_api_key: Optional[str] = None,
):
    try:
        async for chunk in iter_llm_chunks(
            input_data,
            session_id=session_id,
            llm_api_key=llm_api_key,
        ):
            yield chunk
        yield ''
    except Exception as exc:
        logger.exception('Error in handle_llm_input_stream: %s', exc)
        yield f'Error: {str(exc)}'


async def process_text_request(
    input_text: str,
    session_id: Optional[str] = None,
    *,
    llm_api_key: Optional[str] = None,
) -> list:
    return await handle_llm_input(
        input_text,
        streaming=False,
        session_id=session_id,
        llm_api_key=llm_api_key,
    )

def iter_text_stream(
    input_text: str,
    session_id: Optional[str] = None,
    *,
    llm_api_key: Optional[str] = None,
):
    return handle_llm_input_stream(
        input_text,
        session_id,
        llm_api_key=llm_api_key,
    )


shared_llm.register_tool(query_arxiv_tool)
shared_llm.register_tool(query_pubmed_tool)
shared_llm.register_tool(query_policy_tool)
shared_llm.register_tool(query_github_tool)
shared_llm.register_tool(query_chunks_in_document)
shared_llm.register_tool(get_meta_by_id)
shared_llm.register_tool(fetch_markdown_by_id_for_view)
shared_llm.register_tool(fetch_markdown_by_id_for_analysis)
shared_llm.register_tool(get_current_time)
shared_llm.register_tool(get_knowledge_cutoff_date)

__all__ = [
    'A2AHttpApplication',
    'IICAgentExecutor',
    '_build_ping_message',
    '_resolve_sse_ping_interval_seconds',
    'iter_text_stream',
    'process_text_request',
    'send',
    'send_text',
]
