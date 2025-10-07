import os
from datetime import datetime
from typing import Optional
from uuid import uuid4
from contextvars import ContextVar

import httpx
from a2a.client import A2ACardResolver, ClientFactory
from a2a.client.client import ClientConfig
from a2a.types import (
    Message,
    MessageSendConfiguration,
    MessageSendParams,
    TaskStatusUpdateEvent,
)
from a2a.utils.message import new_agent_parts_message

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.types import (
    Message as AgentMessage,
    Part,
    Role,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent as AgentTaskStatusUpdateEvent,
    TextPart,
)

from .agent import register_tool, send, send_sync
from .shared import parse_request

SUPPORTED_AGENTS = {"arxiv", "pubmed"}
DEFAULT_OUTPUT_MODES = ["text/plain", "application/json", "text/markdown"]
SUB_AGENT_ENV_FALLBACKS = {
    "arxiv": [
        "ROOT_AGENT_ARXIV_CARD_URL",
        "ARXIV_A2A_CARD_URL",
        "API_A2A_CARD_URL",
    ],
    "pubmed": [
        "ROOT_AGENT_PUBMED_CARD_URL",
        "PUBMED_A2A_CARD_URL",
        "API_PUBMED_A2A_CARD_URL",
    ],
}

_CURRENT_SESSION_ID: ContextVar[Optional[str]] = ContextVar("ROOT_AGENT_SESSION_ID", default=None)


def _get_system_instruction(session_id: Optional[str]) -> str:
    today = datetime.utcnow().strftime("%Y-%m-%d")
    session_hint = session_id or "automatically forwarded by the system"
    return f"""
You are the II Commons root research agent. Date: {today}.

Responsibilities:
- Interpret the user's research question.
- Decide which upstream scholarly agent(s) to consult.
- Query them via the provided `call_agent` function and consolidate their answers.
- Deliver a concise, trustworthy reply in the user's language. Summaries must be grounded in returned content only.

Available upstream agents (accessed strictly via A2A conversations):
1. arxiv — technical and quantitative literature (computer science, physics, math, etc.).
2. pubmed — biomedical and clinical literature.

call_agent(agent: Literal['arxiv','pubmed'], prompt: str)
- `agent`: which upstream agent to enlist.
- `prompt`: the question or instruction you want that agent to handle.
- Returns structured JSON including `response_text` and `chunks` extracted from the upstream dialogue.

Guidelines:
- Think first: analyse the user request, determine which knowledge base(s) apply.
- If uncertain or spanning multiple domains, call multiple agents and compare their responses.
- You may call the same agent more than once to refine queries or fetch metadata.
- Preserve evidence: cite which upstream agent supplied which insight when composing your final answer.
- Mention if an upstream agent produced no results or errors and suggest next steps.
- Never fabricate paper details or citations. Only recount information obtained from upstream responses.
- If the user requests structured output, assemble it from upstream data rather than inventing fields.
""".strip()


def _message_to_text(message) -> str:
    if message is None:
        return ""
    parts = getattr(message, "parts", None)
    if not parts:
        return ""
    fragments: list[str] = []
    for part in parts:
        text = getattr(part, "text", None)
        if text:
            fragments.append(text)
            continue
        root = getattr(part, "root", None)
        if root is not None:
            text = getattr(root, "text", None)
            if text:
                fragments.append(text)
    return "".join(fragments)


def _serialize_chunk(chunk) -> dict:
    if isinstance(chunk, TaskStatusUpdateEvent):
        status = getattr(chunk, "status", None)
        message = getattr(status, "message", None) if status else None
        text = _message_to_text(message)
        state = getattr(status, "state", None)
        state_value = getattr(state, "value", None) if state else None
        return {
            "chunk_type": "TaskStatusUpdateEvent",
            "state": state_value or (state.name if hasattr(state, "name") else str(state) if state else None),
            "text": text,
        }
    if isinstance(chunk, Message):
        text = _message_to_text(chunk)
        return {
            "chunk_type": "Message",
            "role": getattr(chunk, "role", None),
            "text": text,
        }
    return {
        "chunk_type": chunk.__class__.__name__,
        "text": _message_to_text(chunk),
    }


def _resolve_agent_card_url(agent: str) -> Optional[str]:
    keys = SUB_AGENT_ENV_FALLBACKS.get(agent, [])
    for key in keys:
        value = os.getenv(key)
        if value:
            return value.rstrip("/")
    return None


async def _call_agent_via_a2a(agent: str, prompt: str, session_id: str):
    base_url = _resolve_agent_card_url(agent)
    if not base_url:
        raise ValueError(f"No card URL configured for agent '{agent}'.")

    timeout = httpx.Timeout(180.0)
    async with httpx.AsyncClient(timeout=timeout) as httpx_client:
        resolver = A2ACardResolver(httpx_client=httpx_client, base_url=base_url)
        card = await resolver.get_agent_card()
        streaming = bool(getattr(card, "capabilities", None) and card.capabilities.streaming)

        client_config = ClientConfig(
            httpx_client=httpx_client,
            streaming=streaming,
            polling=not streaming,
            accepted_output_modes=DEFAULT_OUTPUT_MODES,
        )
        factory = ClientFactory(client_config)
        client = factory.create(card)

        ctx_id = session_id
        message = Message(
            role="user",
            parts=[{"kind": "text", "text": prompt}],
            message_id=str(uuid4()),
            context_id=ctx_id,
        )

        async def consume(iterator):
            collected_text: list[str] = []
            chunk_payload: list[dict] = []
            async for chunk in iterator:
                info = _serialize_chunk(chunk)
                chunk_payload.append(info)
                text = info.get("text")
                if text:
                    collected_text.append(text)
            return "".join(collected_text).strip(), chunk_payload

        if streaming:
            config = MessageSendConfiguration(
                accepted_output_modes=DEFAULT_OUTPUT_MODES,
                blocking=False,
            )
            params = MessageSendParams(message=message, configuration=config)
            response_text, chunks = await consume(
                client._transport.send_message_streaming(params, context=None)
            )
        else:
            response_text, chunks = await consume(client.send_message(message))

    return {
        "agent": agent,
        "context_id": ctx_id,
        "response_text": response_text,
        "chunks": chunks,
        "card": {
            "name": getattr(card, "name", None),
            "description": getattr(card, "description", None),
            "url": getattr(card, "url", base_url),
        },
    }


async def call_agent(agent: str, prompt: str) -> dict:
    agent_key = (agent or "").strip().lower()
    if agent_key not in SUPPORTED_AGENTS:
        return {
            "agent": agent,
            "error": f"Unsupported agent '{agent}'. Supported agents: {sorted(SUPPORTED_AGENTS)}",
        }
    if not isinstance(prompt, str) or not prompt.strip():
        return {
            "agent": agent_key,
            "error": "Parameter 'prompt' must be a non-empty string.",
        }
    session_id = _CURRENT_SESSION_ID.get()
    if not session_id:
        return {
            "agent": agent_key,
            "error": "Session context unavailable. Root agent must forward the session id automatically.",
        }
    try:
        return await _call_agent_via_a2a(agent_key, prompt.strip(), session_id)
    except Exception as exc:
        return {
            "agent": agent_key,
            "error": str(exc),
        }


register_tool(call_agent)


async def handle_llm_input(
    input_data: str,
    streaming: bool = False,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    instruction = _get_system_instruction(session_id)
    if streaming:
        return handle_llm_input_stream(
            input_data,
            session_id,
            instruction,
            gemini_token=gemini_token,
        )
    try:
        text = send_sync(
            session_id,
            input_data,
            instruction,
            gemini_token=gemini_token,
        )
        if text:
            return [{"text": text, "kind": "text"}]
        return [{"text": "Something went wrong. Please try again.", "kind": "text"}]
    except Exception as exc:
        print(f"Error in handle_llm_input: {exc}")
        return [{"text": f"Error: {str(exc)}", "kind": "text"}]


async def handle_llm_input_stream(
    input_data: str,
    session_id: Optional[str],
    instruction: str,
    *,
    gemini_token: Optional[str] = None,
):
    try:
        for chunk in send(
            session_id,
            input_data,
            instruction,
            gemini_token=gemini_token,
        ):
            if chunk:
                yield chunk
        yield ""
    except Exception as exc:
        print(f"❌ Error in handle_llm_input_stream: {exc}")
        yield f"Error: {str(exc)}"


async def process_text_sync(
    input_text: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
) -> list:
    return await handle_llm_input(
        input_text,
        streaming=False,
        session_id=session_id,
        gemini_token=gemini_token,
    )


async def process_data_sync(input_data) -> list:
    method = input_data.get("method") if isinstance(input_data, dict) else None
    if method:
        return [{
            "data": {
                "error": "Root agent expects free-form text queries. Please send a text query instead of a structured method call.",
            },
            "kind": "data",
        }]
    return [{
        "data": {
            "error": "Invalid payload. Provide a text query describing the papers you need.",
        },
        "kind": "data",
    }]


class RootAgent:
    async def invoke(self, context: RequestContext):
        (
            input_text,
            input_data,
            is_streaming,
            session_id,
            gemini_token,
        ) = parse_request(context)

        token = _CURRENT_SESSION_ID.set(session_id)
        try:
            if input_data is not None:
                result = await process_data_sync(input_data)
                yield result
                return

            if input_text is not None:
                if is_streaming:
                    instruction = _get_system_instruction(session_id)
                    async for chunk in handle_llm_input_stream(
                        input_text,
                        session_id,
                        instruction,
                        gemini_token=gemini_token,
                    ):
                        yield chunk
                else:
                    result = await process_text_sync(
                        input_text,
                        session_id=session_id,
                        gemini_token=gemini_token,
                    )
                    yield result
                return

            error_result = [{"data": {"error": "No valid input data found"}, "kind": "data"}]
            yield error_result
        finally:
            _CURRENT_SESSION_ID.reset(token)


class RootAgentExecutor(AgentExecutor):
    def __init__(self):
        self.agent = RootAgent()

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        streamed = False
        buffered_payload = None
        task_id = context.task_id
        context_id = context.context_id
        stream_message_id = str(uuid4())
        accumulated_text = ""

        async for chunk in self.agent.invoke(context):
            if isinstance(chunk, list):
                buffered_payload = chunk
                continue

            if chunk is None:
                continue

            chunk_text = chunk if isinstance(chunk, str) else str(chunk)
            if not chunk_text:
                continue

            if task_id is None:
                raise ValueError("Streaming execution requires a task_id")
            if context_id is None:
                raise ValueError("Streaming execution requires a context_id")

            streamed = True
            accumulated_text += chunk_text
            message = AgentMessage(
                role=Role.agent,
                message_id=stream_message_id,
                parts=[TextPart(text=chunk_text)],
                task_id=task_id,
                context_id=context_id,
            )
            status = TaskStatus(
                state=TaskState.working,
                message=message,
            )
            event = AgentTaskStatusUpdateEvent(
                task_id=task_id,
                context_id=context_id,
                status=status,
                final=False,
            )
            await event_queue.enqueue_event(event)

        if streamed:
            final_message = None
            if accumulated_text:
                final_message = AgentMessage(
                    role=Role.agent,
                    message_id=stream_message_id,
                    parts=[TextPart(text=accumulated_text)],
                    task_id=task_id,
                    context_id=context_id,
                )
            final_status = TaskStatus(state=TaskState.completed, message=final_message)
            final_event = AgentTaskStatusUpdateEvent(
                task_id=task_id,
                context_id=context_id,
                status=final_status,
                final=True,
            )
            await event_queue.enqueue_event(final_event)
            return

        if buffered_payload is None:
            return

        text_segments = []
        for entry in buffered_payload:
            if isinstance(entry, dict):
                text_value = entry.get("text")
                if text_value:
                    text_segments.append(text_value)
                    continue
                data_value = entry.get("data")
                if data_value is not None:
                    text_segments.append(str(data_value))
                    continue
            elif isinstance(entry, str):
                text_segments.append(entry)
            else:
                text_segments.append(str(entry))

        combined_text = "".join(text_segments)

        part = Part(root=TextPart(kind="text", text=combined_text))
        message = new_agent_parts_message([part])
        await event_queue.enqueue_event(message)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise Exception("cancel not supported")


__all__ = [
    "RootAgent",
    "RootAgentExecutor",
]
