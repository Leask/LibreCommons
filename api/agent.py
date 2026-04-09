import asyncio
import json
import os
import traceback
import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from typing import Any, List, Optional

import lib.ai as shared_ai

from a2a.extensions.common import HTTP_EXTENSION_HEADER
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.apps import A2AStarletteApplication
from a2a.server.context import ServerCallContext
from a2a.server.events import EventQueue
from a2a.types import (
    JSONRPCErrorResponse,
    JSONRPCResponse,
    Message,
    Part,
    Role,
    SendStreamingMessageResponse,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
    TextPart,
)
from a2a.utils.message import new_agent_parts_message
from api.auth.gemini import current_gemini_token
from lib.ai import ChatResponseState, build_contents
from lib.arxiv import query_arxiv, query_arxiv_tool
from lib.document import (
    expand_markdown_placeholders as _expand_markdown_placeholders,
    fetch_markdown_by_id_for_analysis as _fetch_markdown_by_id_for_analysis,
    fetch_markdown_by_id_for_view as _fetch_markdown_by_id_for_view,
    get_chunks_ready as _get_chunks_ready,
    get_knowledge_cutoff_date as _get_knowledge_cutoff_date,
    get_markdown_by_id as _get_markdown_by_id,
    get_meta_by_id as _get_meta_by_id,
    get_preview_by_id as _get_preview_by_id,
    query_chunks_in_document as _query_chunks_in_document,
)
from lib.policy_ca import query_policy_ca, query_policy_ca_tool
from lib.pubmed import query_pubmed, query_pubmed_tool
from lib.retrieval import MAX_AUTHORS_AND_ORGS, MAX_RESULTS, parse_request
from sse_starlette.event import ServerSentEvent
from sse_starlette.sse import EventSourceResponse
from starlette.responses import JSONResponse, Response

from .session import (
    add_chat_history_async,
    get_chat_history_async,
    get_or_create_session_async,
)

_DEFAULT_SSE_PING_INTERVAL_SECONDS = 15


def _resolve_sse_ping_interval_seconds() -> int:
    raw_value = os.getenv('A2A_SSE_PING_INTERVAL_SECONDS')
    if raw_value is None or raw_value == '':
        return _DEFAULT_SSE_PING_INTERVAL_SECONDS

    try:
        parsed = int(raw_value)
    except ValueError:
        print(
            'Invalid A2A_SSE_PING_INTERVAL_SECONDS value '
            f'{raw_value!r}; falling back to '
            f'{_DEFAULT_SSE_PING_INTERVAL_SECONDS}s.',
            flush=True,
        )
        return _DEFAULT_SSE_PING_INTERVAL_SECONDS

    if parsed <= 0:
        print(
            'A2A_SSE_PING_INTERVAL_SECONDS must be positive; '
            f'got {parsed}. Falling back to '
            f'{_DEFAULT_SSE_PING_INTERVAL_SECONDS}s.',
            flush=True,
        )
        return _DEFAULT_SSE_PING_INTERVAL_SECONDS

    return parsed


def _build_ping_message() -> ServerSentEvent:
    timestamp = datetime.now(timezone.utc).isoformat()
    return ServerSentEvent(comment=f'a2a-ping {timestamp}')


class ConfigurableA2AStarletteApplication(A2AStarletteApplication):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._sse_ping_interval_seconds = (
            _resolve_sse_ping_interval_seconds()
        )

    @property
    def sse_ping_interval_seconds(self) -> int:
        return self._sse_ping_interval_seconds

    def _create_response(
        self,
        context: ServerCallContext,
        handler_result: (
            AsyncGenerator[SendStreamingMessageResponse]
            | JSONRPCErrorResponse
            | JSONRPCResponse
        ),
    ) -> Response:
        headers = {}
        if exts := context.activated_extensions:
            headers[HTTP_EXTENSION_HEADER] = ', '.join(sorted(exts))

        if isinstance(handler_result, AsyncGenerator):
            async def event_generator(
                stream: AsyncGenerator[SendStreamingMessageResponse],
            ) -> AsyncGenerator[dict[str, str]]:
                async for item in stream:
                    yield {
                        'data': item.root.model_dump_json(
                            exclude_none=True,
                        )
                    }

            return EventSourceResponse(
                event_generator(handler_result),
                headers=headers,
                ping=self._sse_ping_interval_seconds,
                ping_message_factory=_build_ping_message,
            )

        if isinstance(handler_result, JSONRPCErrorResponse):
            return JSONResponse(
                handler_result.model_dump(
                    mode='json',
                    exclude_none=True,
                ),
                headers=headers,
            )

        return JSONResponse(
            handler_result.root.model_dump(
                mode='json',
                exclude_none=True,
            ),
            headers=headers,
        )


def _resolve_gemini_token(gemini_token: Optional[str]) -> Optional[str]:
    normalized_token = gemini_token.strip() if gemini_token else None
    if normalized_token:
        return normalized_token
    return current_gemini_token.get()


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
    gemini_token: Optional[str] = None,
) -> str:
    chunks: list[str] = []
    try:
        async for chunk in send(
            session_id=session_id,
            message=message,
            system_instruction=system_instruction,
            yield_thinking=yield_thinking,
            yield_tools=yield_tools,
            gemini_token=gemini_token,
        ):
            chunks.append(chunk)
    except Exception as exc:
        print(f'Error in send_text: {exc}')
        print(f'Traceback: {traceback.format_exc()}')
        raise
    return ''.join(chunks)


async def send(
    session_id: Optional[str],
    message: str,
    system_instruction: Optional[str] = None,
    yield_thinking: bool = False,
    yield_tools: bool = False,
    *,
    gemini_token: Optional[str] = None,
    template_expender=None,
):
    normalized_session_id, contents = await _prepare_request(
        session_id,
        message,
    )
    state = ChatResponseState()
    resolved_gemini_token = _resolve_gemini_token(gemini_token)

    try:
        async for chunk in shared_ai.stream_chat_response(
            contents,
            system_instruction=system_instruction,
            gemini_token=resolved_gemini_token,
            yield_thinking=yield_thinking,
            yield_tools=yield_tools,
            template_expender=template_expender,
            state=state,
        ):
            yield chunk
    except Exception as exc:
        print(f'Error in send: {exc}')
        print(f'Traceback: {traceback.format_exc()}')
        yield f'Error in agent: {exc}'

    shared_ai.log_usage('send', state.usage_metadata, normalized_session_id)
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
- When users mention a known California agency, program, or document family, apply policy filters (especially `source_slugs`, jurisdiction, issuing body, status, and date range) to narrow scope before broad semantic expansion.

Currently system datetime is {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}.
Your knowledge cutoff dates are {cutoff_dates or 'unknown'}.

Documents in the system are uniquely indexed using a unified, encoded ID format: `[SOURCE]:[ID_TYPE]:[ID]`, examples:
- arXiv paper ID with hash encoded: `arxiv:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`
- arXiv paper ID with official paper_id encoded: `arxiv:paper_id:xxxx.xxxxx`
- PubMed article ID with hash encoded: `pubmed:hash:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
- PubMed article ID with pmid encoded: `pubmed:pmid:xxxxxxxxxx`
- PubMed article ID with pmcid encoded: `pubmed:pmcid:xxxxxxxxxx`
- PubMed article ID with doi encoded: `pubmed:doi:xx.xxxx/xxxxx`
- Policy document ID with doc_text_id encoded: `policy_ca:doc_text_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
- Policy chunk ID encoded: `policy_ca:chunk_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`

If the user's input does not conform to our unified ID format, or the ID segment is encoded in the URL, you need to parse the ID segment and reformat it based on its structural characteristics and combine it with the context to match our unified ID format. This is required because our internal tools only accept a unified ID format.

You will have access to external tools to help you complete tasks, including:
- Search research papers by descriptions and keywords with configurable filters.
- Search research papers by other metadata fields even without a description or keywords.
- Query document chunks using by topic description or keyword search.
- Retrieve structured metadata for a research paper by its ID.
- Retrieve markdown summaries for a research paper by its ID.
- `google_search` tool: Used to search for topic-related information, the latest papers, research progress, and more. When a user wants updated data, you can use this tool to obtain supplemental information. You may combine the built-in lookup tools with external search tools to merge the results for the user.

Please use the available tools when appropriate to obtain the latest document information. If the user's question is not related to arXiv papers, PubMed articles, or policy/legal documents, politely inform them and offer relevant suggestions.

You should attempt to infer the user's intent by considering the context, even if the input contains misspellings or incomplete words. If a user's input is a technical term, a specific keyword, or a well-defined topic, the system can immediately begin generating related suggestions and assembling parameters for the search. There is no need to wait for further confirmation from the user.

If you really believe the user's question contains insufficient information, you may ask them to provide more details. However, when possible, you should make every effort to understand the user's question, infer their search intent, select suitable tools, and construct potentially useful parameters to complete the task.

When users specify organizations, categories, journal, date range, prioritize using the corresponding filter parameters in your search to refine the results. Even without a specified topic, users can still find relevant documents by applying explicit filtering conditions.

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
- Cite as: [arXiv:{{paper_id}} | {{category1}}, {{category2}}]({{url_source}})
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
- Citation count: {{citation_count}}
- ID: {{id}} # The unified identifier of the article.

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

When you obtain a paper's URL or a specific ID from an external source, you should encode it into our unified ID format. If you find supplementary paper information through `google_search`, you should also organize the data according to the format defined above.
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
            gemini_token,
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
                    gemini_token=gemini_token,
                ):
                    yield chunk
            else:
                result = await process_text_request(
                    input_text,
                    session_id,
                    gemini_token=gemini_token,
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
            streamed = True
            accumulated_text += chunk_text
            message = Message(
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
            event = TaskStatusUpdateEvent(
                task_id=task_id,
                context_id=context_id,
                status=status,
                final=False,
            )
            await event_queue.enqueue_event(event)
            await asyncio.sleep(0)
        if streamed:
            final_message = None
            if accumulated_text:
                final_message = Message(
                    role=Role.agent,
                    message_id=stream_message_id,
                    parts=[TextPart(text=accumulated_text)],
                    task_id=task_id,
                    context_id=context_id,
                )
            final_status = TaskStatus(
                state=TaskState.completed,
                message=final_message,
            )
            final_event = TaskStatusUpdateEvent(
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
        part = Part(root=TextPart(kind='text', text=combined_text))
        message = new_agent_parts_message(
            [part],
            context_id=context_id,
            task_id=task_id,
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
    gemini_token: Optional[str] = None,
):
    if streaming:
        return handle_llm_input_stream(
            input_data,
            session_id,
            gemini_token=gemini_token,
        )

    try:
        system_instruction = await get_system_instruction()
        text = await send_text(
            session_id,
            input_data,
            system_instruction,
            gemini_token=gemini_token,
        )
        if text:
            expanded_text = await expand_markdown_placeholders(text)
            return [{'text': expanded_text, 'kind': 'text'}]
        return [{'text': 'Something went wrong. Please try again.', 'kind': 'text'}]
    except Exception as exc:
        print(f'Error in handle_llm_input: {exc}')
        return [{'text': f'Error: {str(exc)}', 'kind': 'text'}]


async def iter_llm_chunks(
    input_data: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    system_instruction = await get_system_instruction()
    async for chunk in send(
        session_id,
        input_data,
        system_instruction,
        gemini_token=gemini_token,
        template_expender=expand_markdown_placeholders,
    ):
        if chunk:
            yield chunk


async def handle_llm_input_stream(
    input_data: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    try:
        async for chunk in iter_llm_chunks(
            input_data,
            session_id=session_id,
            gemini_token=gemini_token,
        ):
            yield chunk
        yield ''
    except Exception as exc:
        print(f'❌ Error in handle_llm_input_stream: {exc}')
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
    gemini_token: Optional[str] = None,
) -> list:
    return await handle_llm_input(
        input_text,
        streaming=False,
        session_id=session_id,
        gemini_token=gemini_token,
    )


async def process_data_request(input_data) -> list:
    return await handle_data_input(input_data)


def iter_text_stream(
    input_text: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    return handle_llm_input_stream(
        input_text,
        session_id,
        gemini_token=gemini_token,
    )


async def fetch_markdown_by_id_for_analysis(identifier: str):
    return await _fetch_markdown_by_id_for_analysis(identifier)


async def fetch_markdown_by_id_for_view(identifier: str):
    return await _fetch_markdown_by_id_for_view(identifier)


async def expand_markdown_placeholders(text: str) -> str:
    return await _expand_markdown_placeholders(text)


async def get_meta_by_id(identifier: str) -> dict:
    return await _get_meta_by_id(identifier)


async def get_knowledge_cutoff_date() -> dict[str, str | None]:
    return await _get_knowledge_cutoff_date()


async def get_markdown_by_id(
    identifier: str,
    force_fetch: bool = False,
    fast: bool = False,
) -> tuple[Optional[str], Optional[str]]:
    return await _get_markdown_by_id(
        identifier,
        force_fetch=force_fetch,
        fast=fast,
    )


async def get_preview_by_id(
    identifier: str,
    refresh: bool = False,
) -> Optional[str]:
    return await _get_preview_by_id(identifier, refresh=refresh)


async def get_chunks_ready(
    document_id: str,
    dry_run: bool = False,
) -> bool:
    return await _get_chunks_ready(document_id, dry_run=dry_run)


async def query_chunks_in_document(
    document_id: str,
    topic_or_keyword: str,
    limit: int = 3,
) -> List[str]:
    return await _query_chunks_in_document(
        document_id,
        topic_or_keyword,
        limit=limit,
    )


shared_ai.register_tool(query_arxiv_tool)
shared_ai.register_tool(query_pubmed_tool)
shared_ai.register_tool(query_policy_ca_tool)
shared_ai.register_tool(query_chunks_in_document)
shared_ai.register_tool(get_meta_by_id)
shared_ai.register_tool(fetch_markdown_by_id_for_view)
shared_ai.register_tool(fetch_markdown_by_id_for_analysis)

__all__ = [
    'ConfigurableA2AStarletteApplication',
    'IICAgentExecutor',
    '_build_ping_message',
    '_resolve_sse_ping_interval_seconds',
    'fetch_markdown_by_id_for_analysis',
    'fetch_markdown_by_id_for_view',
    'get_chunks_ready',
    'get_knowledge_cutoff_date',
    'get_markdown_by_id',
    'get_meta_by_id',
    'get_preview_by_id',
    'iter_text_stream',
    'process_data_request',
    'process_text_request',
    'query_chunks_in_document',
    'send',
    'send_text',
]
