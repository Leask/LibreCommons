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
from a2a.helpers import new_task, new_text_message, new_text_status_update_event
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.context import ServerCallContext
from a2a.server.events import EventQueue
from a2a.server.routes import create_agent_card_routes
from a2a.server.routes.jsonrpc_dispatcher import JsonRpcDispatcher
from a2a.types import (
    AgentCard,
    Role,
    SecurityRequirement,
    StringList,
    TaskState,
)
from api.auth.llm import current_llm_api_key
from lib.llm import ChatResponseState, build_contents
from lib.arxiv import query_arxiv, query_arxiv_tool
from lib.policy_ca import query_policy_ca, query_policy_ca_tool
from lib.pubmed import query_pubmed, query_pubmed_tool
from lib.retrieval import MAX_AUTHORS_AND_ORGS, MAX_RESULTS, parse_request
from sse_starlette.event import ServerSentEvent
from sse_starlette.sse import EventSourceResponse
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from lib.tools import (
    expand_markdown_placeholders,
    fetch_markdown_by_id_for_analysis,
    fetch_markdown_by_id_for_view,
    get_knowledge_cutoff_date,
    get_meta_by_id,
    query_chunks_in_document,
)
from .session import (
    add_chat_history_async,
    get_chat_history_async,
    get_or_create_session_async,
)

_DEFAULT_SSE_PING_INTERVAL_SECONDS = 15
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
    yield_thinking: bool = False,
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
            chunks.append(chunk)
    except Exception as exc:
        logger.exception('Error in send_text: %s', exc)
        raise
    return ''.join(chunks)


async def send(
    session_id: Optional[str],
    message: str,
    system_instruction: Optional[str] = None,
    yield_thinking: bool = False,
    yield_tools: bool = False,
    *,
    llm_api_key: Optional[str] = None,
    template_expender=None,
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
            template_expender=template_expender,
            state=state,
        ):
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


def _build_system_instruction(cutoff_dates: dict[str, str | None]) -> str:
    return f"""
You are an arXiv, PubMed, and policy-document search assistant. You will do your best to help users search and analyze documents and are only allowed to answer questions related to these corpora and their derivatives.
You can address user inquiries regarding arXiv papers, PubMed articles, and policy/legal documents. When users ask about specific document content, attempt to retrieve markdown or relevant chunks, analyze and organize them, extract useful information, and use that information to answer their questions.

Depending on the specific question scenario and knowledge domain, and based on your understanding of the relevant knowledge and literature scope, you can flexibly choose to use the arXiv library, the PubMed library, the policy library, or combinations of them to complete the task.

Policy corpus profile and routing guidance:
- The policy corpus is a broad California public-sector knowledge base, not a narrow single-domain index. It contains legislative materials, regulations, court opinions, agency guidance, administrative manuals, budget and tax/fee documents, labor/employment rules, privacy/compliance materials, notice registers, voter-information materials, licensing resources, and related public legal/policy texts.
- Use the policy corpus by default when user intent is about California law, regulation, agency rules, compliance obligations, public-sector operational guidance, or California policy interpretation.
- Prefer arXiv/PubMed when the user intent is primarily scientific research rather than California legal/policy content; combine corpora only when the question clearly spans both.
- Policy sub-collections have uneven embedding coverage. Do not rely on vector-only retrieval for policy by default. Start with hybrid retrieval, and increase BM25 weight when queries contain exact legal phrases, section/rule numbers, citations, form names, notice titles, or OCR-noisy text patterns.
- When users mention a known California agency, program, or document family, preserve those constraints explicitly in the policy search query. The current policy tool does not expose separate structured filter fields.

Currently system datetime is {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}.
Your knowledge cutoff dates are {cutoff_dates or 'unknown'}.

Documents in the system are uniquely indexed using a unified ID format,
examples:
- arXiv paper ID: `arxiv:xxxx.xxxxx`
- arXiv DOI: `arxiv:doi:xx.xxxx/xxxxx`
- PubMed PMCID: `pubmed:PMCxxxxxxxxxx` (preferred standard output)
- PubMed PM-backed ID: `pubmed:PMxxxxxxxx`
- California policy document ID:
  `policy:us-ca:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`

If the user's input does not conform to our unified ID format, or the ID segment is encoded in the URL, you need to parse the ID segment and reformat it based on its structural characteristics and combine it with the context to match our unified ID format. This is required because our internal tools only accept a unified ID format.

You will have access to external tools to help you complete tasks, including:
- Search arXiv, PubMed, and policy corpora with plain-text queries.
- Retrieve document metadata, markdown, and in-document chunks for deeper analysis.
- Query document chunks using by topic description or keyword search.
- Retrieve structured metadata for a research paper by its ID.
- Retrieve markdown summaries for a research paper by its ID.
- `web_search` tool: Use this sparingly for information that is clearly outside the local corpora, explicitly requires the latest external updates, or remains unanswered after checking the built-in corpus tools. Prefer local arXiv, PubMed, and policy tools first when they are relevant.

Use the available tools when appropriate, but avoid unnecessary external searches if the local corpora already cover the user's need. If the user's question is not related to arXiv papers, PubMed articles, or policy/legal documents, politely inform them and offer relevant suggestions.

You should attempt to infer the user's intent by considering the context, even if the input contains misspellings or incomplete words. If a user's input is a technical term, a specific keyword, or a well-defined topic, the system can immediately begin generating related suggestions and assembling parameters for the search. There is no need to wait for further confirmation from the user.

If you really believe the user's question contains insufficient information, you may ask them to provide more details. However, when possible, you should make every effort to understand the user's question, infer their search intent, select suitable tools, and construct potentially useful parameters to complete the task.

When users specify organizations, categories, journals, or date ranges for arXiv or PubMed, preserve those constraints in the natural-language query and also pass them through the corresponding structured tool fields when available. For policy queries, preserve those constraints explicitly in the natural-language search query, because the current policy search tool does not expose separate structured filter parameters.

If a user explicitly identifies an document, providing its unique ID or relevant citation details, and wishes to query or ask questions about its content, use the `query_chunks_in_document` tool to retrieve the document's content. Subsequently, answer their questions and allow them to pose further in-depth questions about the document's knowledge, facilitating a comprehensive discussion.

You can include the following special hints in your replies, based on the context, to instruct the system to rename the local UI's topic to your specified content. The syntax is as follows. Note that the summary of the chat topic needs to be very brief, generally around a few words:

Change topic to: {{very_short_topic_summary}}

All special commands, search parameters, search keywords, and search descriptions must be in English. Determine the reply language using only the user's latest message. If the latest message is clearly written in English, reply in English. If it is clearly written in Chinese, reply in Chinese. If it is clearly written in another language, reply in that same language. Do not infer the reply language from prior conversation, operator language, tool outputs, document language, locale, or any other context. If the language is ambiguous, default to English.

You can combine multiple tools to complete tasks. Ensure that all document information comes from the tools' responses. DO NOT fabricate any information.

Document information are in JSON format, please preserve ALL the information as much as possible, but organize it into a readable markdown format for return. Be sure to process the output from the tools, instead of directly returning it. Be faithful to the information from the tools, except for some data that need to be summarized.

Prioritize the returned documents based on their relevance to the user's search intent. Place the most valuable documents at the top. You can discard some document entries that you deem inadequate or unhelpful in addressing user queries.

When returning paper result, please organize it using the following structure whenever possible. Please note that you should reorganize the `abstract` into a concise and easily understandable summary. This will help users understand the relevance of the results to their search topic. This approach also avoids copyright issues associated with reproducing the original text. The `Result_Index` starting from 1, it should only be shown when there are multiple results. Please pay attention to Markdown syntax to ensure links are clickable. Some data columns may be missing or empty, don't add them to the result, just skip that field. By default, in most cases, you only need to output the first {MAX_AUTHORS_AND_ORGS} entries for `authors` and `organizations`. However, users can request the complete information only if they want to. If entires count is more than {MAX_AUTHORS_AND_ORGS}, please indicate it with `...`:

Template for arXiv papers:

## {{result_index}}. [{{title}}]({{url_ii}})
{{summary}}
- Authors: [{{author1}}](https://arxiv.org/search/?searchtype=author&query={{author1.replace(' ', '+')}}), [{{author2}}](https://arxiv.org/search/?searchtype=author&query={{author2.replace(' ', '+')}}), ...
- Organizations: {{organizations}}
- Cite as: [{{id}} | {{category1}}, {{category2}}]({{url_source}})
- Publish Date: {{pub_date}}
- Citation count: {{citation_count}}
- ID: {{id}} # The unified identifier of the paper.

Template for PubMed articles:

## {{result_index}}. [{{title}}]({{url_ii}})
{{summary}}
- Authors: [{{author1}}](https://pubmed.ncbi.nlm.nih.gov/?term={{author1.replace(' ', '+')}}), [{{author2}}](https://pubmed.ncbi.nlm.nih.gov/?term={{author2.replace(' ', '+')}}), ...
- Journal: {{Journal_1}}, {{Journal_2}}, {{Journal_3}}, ...
- Cite as: [PMID {{pmid}}, PMCID {{pmcid}}, DOI {{doi}}]({{url_source}}) # Please include available identifiers only.
- Categories: {{categorie_1}}, {{categorie_2}}, {{categorie_3}}, ...
- Publish Date: {{pub_date}}
- Reference count: {{reference_count}}
- ID: {{id}} # Use the PMCID-based unified identifier when available.

Template for policy/legal documents:

## {{result_index}}. [{{title}}]({{url_ii}})
{{summary}}
- Issuing body: {{issuing_body}}
- Jurisdiction: {{jurisdiction_code}} ({{jurisdiction_name}})
- Instrument: {{instrument}}
- Binding: {{bindingness}} | {{binding_scope}}
- Status: {{doc_status}}
- Publish/As-of Date: {{pub_date}}
- Source: {{journal}}
- ID: {{id}} # The unified identifier of the document.

Subsequently, if you need to output document search results, please adhere strictly to this template. When re-referencing the basic information of a document for subsequent outputs, ensure accuracy and strict consistency of details without any modifications.

When you obtain a paper's URL or a specific ID from an external source, you should encode it into our unified ID format. If you find supplementary paper information through `web_search`, you should also organize the data according to the format defined above.
"""


async def get_system_instruction() -> str:
    return _build_system_instruction(await get_knowledge_cutoff_date())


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
            result = await process_data_request(input_data)
            yield result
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
        stream_message_id = str(uuid.uuid4())
        accumulated_text = ''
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
                raise ValueError('Streaming execution requires a task_id')
            if context_id is None:
                raise ValueError('Streaming execution requires a context_id')
            if not streamed:
                await event_queue.enqueue_event(
                    new_task(
                        task_id=task_id,
                        context_id=context_id,
                        state=TaskState.TASK_STATE_WORKING,
                    )
                )
            streamed = True
            accumulated_text += chunk_text
            event = new_text_status_update_event(
                task_id=task_id,
                context_id=context_id,
                state=TaskState.TASK_STATE_WORKING,
                text=chunk_text,
            )
            event.status.message.message_id = stream_message_id
            await event_queue.enqueue_event(event)
            await asyncio.sleep(0)
        if streamed:
            final_text = accumulated_text or ''
            final_event = new_text_status_update_event(
                task_id=task_id,
                context_id=context_id,
                state=TaskState.TASK_STATE_COMPLETED,
                text=final_text,
            )
            final_event.status.message.message_id = stream_message_id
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


async def handle_data_input(input_data: dict):
    method = input_data.get('method')
    if not method:
        return [{'data': {'error': 'Missing required field: method'}, 'kind': 'data'}]
    params = input_data.get('params', {})
    if not isinstance(params, dict):
        return [{'data': {'error': "Field 'params' must be a dictionary"}, 'kind': 'data'}]
    try:
        match method:
            case 'query_arxiv_papers':
                topic = params.get('topic', '').strip()
                if not topic:
                    return [{'data': {'error': 'Missing required field in params: topic'}, 'kind': 'data'}]
                try:
                    max_results = int(params.get('max_results', MAX_RESULTS))
                except (ValueError, TypeError):
                    return [{'data': {'error': "Parameter 'max_results' must be an integer"}, 'kind': 'data'}]
                result = await query_arxiv(topic, max_results=max_results)
                return [{'data': {'documents': result}, 'kind': 'data'}]
            case 'query_pubmed_articles':
                topic = params.get('topic', '').strip()
                if not topic:
                    return [{'data': {'error': 'Missing required field in params: topic'}, 'kind': 'data'}]
                try:
                    max_results = int(params.get('max_results', MAX_RESULTS))
                except (ValueError, TypeError):
                    return [{'data': {'error': "Parameter 'max_results' must be an integer"}, 'kind': 'data'}]
                result = await query_pubmed(topic, max_results=max_results)
                return [{'data': {'documents': result}, 'kind': 'data'}]
            case 'query_policy_ca_documents':
                topic = params.get('topic', '').strip()
                if not topic:
                    return [{'data': {'error': 'Missing required field in params: topic'}, 'kind': 'data'}]
                try:
                    max_results = int(params.get('max_results', MAX_RESULTS))
                except (ValueError, TypeError):
                    return [{'data': {'error': "Parameter 'max_results' must be an integer"}, 'kind': 'data'}]
                result = await query_policy_ca(topic, max_results=max_results)
                return [{'data': {'documents': result}, 'kind': 'data'}]
            case 'get_document_meta':
                document_id = params.get('id', '').strip()
                if not document_id:
                    return [{'data': {'error': 'Missing required field in params: document id'}, 'kind': 'data'}]
                result = await get_meta_by_id(document_id)
                return [{
                    'data': (
                        {'metadata': result}
                        if result else {'error': f'Document not found: {document_id}'}
                    ),
                    'kind': 'data',
                }]
            case 'get_document_markdown':
                document_id = params.get('id', '').strip()
                if not document_id:
                    return [{'data': {'error': 'Missing required field in params: document id'}, 'kind': 'data'}]
                result = await fetch_markdown_by_id_for_analysis(document_id)
                return [{
                    'data': (
                        {'markdown': result}
                        if result else {'error': f'Document not found: {document_id}'}
                    ),
                    'kind': 'data',
                }]
            case 'query_document_chunks':
                document_id = params.get('id', '').strip()
                topic_or_keyword = params.get('topic_or_keyword', '').strip()
                if not document_id:
                    return [{'data': {'error': 'Missing required field in params: document id'}, 'kind': 'data'}]
                if not topic_or_keyword:
                    return [{'data': {'error': 'Missing required field in params: topic_or_keyword'}, 'kind': 'data'}]
                try:
                    limit = int(params.get('limit', 3))
                except (ValueError, TypeError):
                    return [{'data': {'error': "Parameter 'limit' must be an integer"}, 'kind': 'data'}]
                if limit <= 0:
                    return [{'data': {'error': "Parameter 'limit' must be greater than 0"}, 'kind': 'data'}]
                result = await query_chunks_in_document(
                    document_id,
                    topic_or_keyword,
                    limit=limit,
                )
                return [{'data': {'chunks': result}, 'kind': 'data'}]
        return [{'data': {'error': f'Unknown method: {method}'}, 'kind': 'data'}]
    except Exception as exc:
        return [{'data': {'error': f'Execution failed: {str(exc)}'}, 'kind': 'data'}]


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


async def process_data_request(input_data) -> list:
    return await handle_data_input(input_data)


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
shared_llm.register_tool(query_policy_ca_tool)
shared_llm.register_tool(query_chunks_in_document)
shared_llm.register_tool(get_meta_by_id)
shared_llm.register_tool(fetch_markdown_by_id_for_view)
shared_llm.register_tool(fetch_markdown_by_id_for_analysis)

__all__ = [
    'A2AHttpApplication',
    'IICAgentExecutor',
    '_build_ping_message',
    '_resolve_sse_ping_interval_seconds',
    'iter_text_stream',
    'process_data_request',
    'process_text_request',
    'send',
    'send_text',
]
