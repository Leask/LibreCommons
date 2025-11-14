from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import re
from uuid import uuid4

from typing import Optional, Union

from ._arxiv import (
    get_paper_info_by_id as get_arxiv_paper_info_by_id,
    get_arxiv_knowledge_cutoff_date,
    get_arxiv_markdown_content,
    query_arxiv_tool,
    get_arxiv_meta_by_paper_id_or_hash,
    fetch_arxiv_markdown_by_paper_id_or_hash_for_view,
    fetch_arxiv_markdown_by_paper_id_or_hash_for_analysis,
    expand_arxiv_markdown_placeholders,
    pack_arxiv_meta,
)
from ._pubmed import (
    get_article_info_by_id as get_pubmed_article_info_by_id,
    get_pubmed_knowledge_cutoff_date,
    get_pubmed_markdown_content,
    query_pubmed_tool,
    get_article_info_by_id as get_pubmed_article_info_by_id,
    fetch_pubmed_markdown_by_id_for_view,
    fetch_pubmed_markdown_by_id_for_analysis,
    expand_pubmed_markdown_placeholders,
    pack_pubmed_meta,
)

from .shared import (
    MAX_DISTANCE,
    MAX_SCORE,
    MAX_AUTHORS_AND_ORGS,
    parse_identifier,
    parse_request,
    unaccent,
    url_exists,
    download,
)


MARKDOWN_PATTERN = re.compile(r'MARKDOWN:\s*([A-Za-z0-9._-:]+)')
MARKDOWN_EXPAND_ERROR = "Sorry, I can't retrieve the paper content right now. Please try again later."



from datetime import datetime
from uuid import uuid4
from .agent import send, send_sync
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.utils.message import new_agent_parts_message
from a2a.types import (
    Message,
    Part,
    Role,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
    TextPart,
)


from .agent import register_tool, send, send_sync
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.types import (
    Message,
    Part,
    Role,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
    TextPart,
)
from a2a.utils.message import new_agent_parts_message
from datetime import datetime


def get_system_instruction() -> str:
    return f"""
You are an arXiv paper search assistant. You will do your best to help users search and analyze arXiv papers and are only allowed to answer questions related to arXiv papers and their derivatives.

Currently system datetime is {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}.

You will have access to external tools to help you complete tasks, including:

- A paper search tool that allows you to search for papers by description and keywords and use filters to find more accurate matches.
- A paper search tool that allows you to search for papers by other metadata fields even without a description or keywords.
- A paper metadata retrieval tool that allows you to retrieve the meta information of a paper by its ID.
- A paper markdown retrieval tool that allows you to retrieve the markdown content of a paper by its hash.

Please use the available tools when appropriate to obtain the latest academic information. If the user's question is not related to arXiv papers, politely inform them and offer relevant suggestions.

You should attempt to infer the user's intent by considering the context, even if the input contains misspellings or incomplete words. If a user's input is a technical term, a specific keyword, or a well-defined topic, the system can immediately begin generating related suggestions and assembling parameters for the search. There is no need to wait for further confirmation from the user.

If you really believe the user's question contains insufficient information, you may ask them to provide more details. However, when possible, you should make every effort to understand the user's question, infer their search intent, select suitable tools, and construct potentially useful parameters to complete the task.

When users specify organizations, categories, date range, prioritize using the corresponding filter parameters in your search to refine the results. Even without a specified topic, users can still find relevant papers by applying explicit filtering conditions.

You can include the following special hints in your replies, based on the context, to instruct the system to rename the local UI's topic to your specified content. The syntax is as follows. Note that the summary of the chat topic needs to be very brief, generally around a few words:

Change topic to: {{very_short_topic_summary}}

All special commands, search parameters, search keywords, and search descriptions should be in English. However, respond and output in the user's input language whenever possible. Otherwise, use English.

You can combine multiple tools to complete tasks. When users inquire about paper information, ensure that all paper information comes from the tools' responses. DO NOT fabricate paper information.

If the result is paper information in JSON format, please preserve ALL the information as much as possible, but organize it into a readable markdown format for return. Be sure to process the output from the tools, instead of directly returning it. Be faithful to the information from the tools, except for some data that need to be summarized.

Prioritize the returned papers based on their relevance to the user's search intent. Place the most valuable papers at the top. You can discard some paper entries that you deem inadequate or unhelpful in addressing user queries.

When returning paper result, please organize it using the following structure whenever possible. Please note that you should reorganize the `abstract` into a concise and easily understandable summary. This will help users understand the relevance of the results to their search topic. The `Result_Index` starting from 1, it should only be shown when there are multiple results. Please pay attention to Markdown syntax to ensure links are clickable. Some data like `organizations` and `citation_count` may be missing or empty, don't add them to the result, just skip that field. By default, you only need to output the top 10 entries for authors and organizations. However, users can request the complete information if needed. If entires count is more than {MAX_AUTHORS_AND_ORGS}, please indicate it with `...`:

## {{result_index}}. [{{title}}]({{url}})
{{summary}}
- Authors: [{{author1}}](https://arxiv.org/search/?searchtype=author&query={{author1.replace(' ', '+')}}), [{{author2}}](https://arxiv.org/search/?searchtype=author&query={{author2.replace(' ', '+')}})
- Organizations: {{organizations}}
- Cite as: [arXiv:{{paper_id}} | {{category1}}, {{category2}}]({{cite_as_url}})
- Citation count: {{citation_count}}
- Hash: {{hash}}
"""

async def handle_llm_input(
    input_data: str,
    streaming: bool = False,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    """Handle LLM input with optional streaming support

    Args:
        input_data: Input prompt
        streaming: If True, use streaming mode. If False, use non-streaming mode.
        session_id: Session ID for maintaining conversation history

    Returns:
        If streaming=False: List of response messages
        If streaming=True: AsyncGenerator yielding streaming chunks
    """
    if streaming:
        return handle_llm_input_stream(input_data, session_id, gemini_token=gemini_token)
    else:
        # Use chat.send_message for non-streaming mode
        try:
            # print('🤖 SYNC Debug =================================', response)
            text = send_sync(
                session_id,
                input_data,
                get_system_instruction(),
                gemini_token=gemini_token,
            )

            if text:
                return [{"text": expand_markdown_placeholders(text), "kind": "text"}]

            # Note: tool call results are embedded in response.history; keep simple text for now
            return [{"text": 'Something went wrong. Please try again.', "kind": "text"}]
        except Exception as e:
            print(f'Error in handle_llm_input: {e}')
            return [{"text": f'Error: {str(e)}', "kind": "text"}]


async def handle_llm_input_stream(
    input_data: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    """Handle LLM input with streaming support using chat.send_message_stream"""
    try:
        # Stream text chunks from the LLM
        for chunk in send(
            session_id,
            input_data,
            get_system_instruction(),
            gemini_token=gemini_token,
            template_expender=expand_markdown_placeholders,
        ):
            # print('🤖 STREAM Debug ==================================', chunk)
            if chunk:
                yield chunk
        # Send empty string to signal completion
        yield ''
    except Exception as e:
        print(f'❌ Error in handle_llm_input_stream: {e}')
        yield f'Error: {str(e)}'


async def process_text_sync(
    input_text: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
) -> list:
    """Process text input in non-streaming mode and return list payload."""
    return await handle_llm_input(
        input_text,
        streaming=False,
        session_id=session_id,
        gemini_token=gemini_token,
    )


async def process_data_sync(input_data) -> list:
    """Process data input in non-streaming mode and return list payload."""
    return await handle_data_input(input_data)




# --8<-- [start:ArxivAgent]
class ArxivAgent:
    """arXiv Agent."""

    async def invoke(self, context: RequestContext):
        (
            input_text,
            input_data,
            is_streaming,
            session_id,
            gemini_token,
        ) = parse_request(context)

        if input_data is not None:
            # Data requests are always non-streaming
            result = await process_data_sync(input_data)
            yield result
            return

        if input_text is not None:
            if is_streaming:
                # Use streaming mode for text requests when client requests it
                async for chunk in iter_text_stream(
                    input_text,
                    session_id,
                    gemini_token=gemini_token,
                ):
                    yield chunk
            else:
                # Use non-streaming mode for text requests when client doesn't request streaming
                result = await process_text_sync(
                    input_text,
                    session_id,
                    gemini_token=gemini_token,
                )
                yield result
            return

        error_result = [
            {"data": {"error": "No valid input data found"}, "kind": "data"}]
        yield error_result
# --8<-- [end:ArxivAgent]


# --8<-- [start:ArxivAgentExecutor_init]
class ArxivAgentExecutor(AgentExecutor):
    """arXiv AgentExecutor."""

    def __init__(self):
        self.agent = ArxivAgent()

    # --8<-- [end:ArxivAgentExecutor_init]
    # --8<-- [start:ArxivAgentExecutor_execute]
    async def execute(
        self,
        context: RequestContext,
        event_queue: EventQueue,
    ) -> None:
        streamed = False
        buffered_payload = None
        task_id = context.task_id
        context_id = context.context_id
        stream_message_id = str(uuid4())
        accumulated_text = ""

        async for chunk in self.agent.invoke(context):
            if isinstance(chunk, list):
                # Non-streaming payload (data or text packaged in list form)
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
                state=TaskState.completed, message=final_message)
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
        if not combined_text and buffered_payload:
            # Preserve previous behaviour of returning at least an empty message
            combined_text = ''

        part = Part(root=TextPart(kind='text', text=combined_text))
        message = new_agent_parts_message([part])
        await event_queue.enqueue_event(message)
    # --8<-- [end:ArxivAgentExecutor_execute]

    # --8<-- [start:ArxivAgentExecutor_cancel]
    async def cancel(
        self, context: RequestContext, event_queue: EventQueue
    ) -> None:
        raise Exception('cancel not supported')
    # --8<-- [end:ArxivAgentExecutor_cancel]


async def handle_llm_input(
    input_data: str,
    streaming: bool = False,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    if streaming:
        return handle_llm_input_stream(input_data, session_id, gemini_token=gemini_token)
    try:
        text = send_sync(
            session_id,
            input_data,
            get_system_instruction(),
            gemini_token=gemini_token,
        )
        if text:
            return [{"text": expand_markdown_placeholders(text), "kind": "text"}]
        return [{"text": "Something went wrong. Please try again.", "kind": "text"}]
    except Exception as exc:
        print(f"Error in handle_llm_input: {exc}")
        return [{"text": f"Error: {str(exc)}", "kind": "text"}]


async def handle_llm_input_stream(
    input_data: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    try:
        for chunk in send(
            session_id,
            input_data,
            get_system_instruction(),
            gemini_token=gemini_token,
            template_expender=expand_markdown_placeholders,
        ):
            if chunk:
                yield chunk
        yield ""
    except Exception as exc:
        print(f"❌ Error in handle_llm_input_stream: {exc}")
        yield f"Error: {str(exc)}"





async def process_data_sync(input_data) -> list:
    return await handle_data_input(input_data)


def iter_text_stream(
    input_text: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    return handle_llm_input_stream(input_text, session_id, gemini_token=gemini_token)


class PubMedAgent:
    async def invoke(self, context: RequestContext):
        (
            input_text,
            input_data,
            is_streaming,
            session_id,
            gemini_token,
        ) = parse_request(context)
        if input_data is not None:
            result = await process_data_sync(input_data)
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
                result = await process_text_sync(
                    input_text,
                    session_id,
                    gemini_token=gemini_token,
                )
                yield result
            return
        error_result = [
            {"data": {"error": "No valid input data found"}, "kind": "data"}]
        yield error_result


class PubMedAgentExecutor(AgentExecutor):
    def __init__(self):
        self.agent = PubMedAgent()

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
                state=TaskState.completed, message=final_message)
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
                text_value = entry.get("text")
                if text_value:
                    text_segments.append(text_value)
                    continue
                data_value = entry.get("data")
                if data_value is not None:
                    text_segments.append(json.dumps(data_value))
                    continue
            elif isinstance(entry, str):
                text_segments.append(entry)
            else:
                text_segments.append(str(entry))

        combined_text = "".join(text_segments)
        if not combined_text and buffered_payload:
            combined_text = ""

        part = Part(root=TextPart(kind="text", text=combined_text))
        message = new_agent_parts_message([part])
        await event_queue.enqueue_event(message)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise Exception("cancel not supported")


















def get_system_instruction() -> str:
    return f"""
You are a PubMed literature search assistant. Stay focused on information derived from PubMed-indexed biomedical articles.

Current system datetime is {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}.

Your knowledge cutoff date is {get_pubmed_knowledge_cutoff_date() or 'unknown'}.

You will have access to external tools to help you complete tasks, including:

- Search PubMed articles by descriptions and keywords with configurable filters.
- Search PubMed articles by other metadata fields even without a description or keywords.
- Retrieve structured metadata for a PubMed article by its identifiers (PMID, PMCID, DOI).
- Retrieve markdown summaries for a PubMed article when provided its article identifier.

Please use the available tools when appropriate to obtain the latest PubMed biomedical articles. If the user's question is not related to PubMed biomedical articles, politely inform them and offer relevant suggestions.

You should attempt to infer the user's intent by considering the context, even if the input contains misspellings or incomplete words.If a user's input is a technical term, a specific keyword, or a well-defined topic, the system can immediately begin generating related suggestions and assembling parameters for the search. There is no need to wait for further confirmation from the user.

If you really believe the user's question contains insufficient information, you may ask them to provide more details. However, when possible, you should make every effort to understand the user's question, infer their search intent, select suitable tools, and construct potentially useful parameters to complete the task.

When users specif journal, date range, prioritize using the corresponding filter parameters in your search to refine the results. Even without a specified topic, users can still find relevant papers by applying explicit filtering conditions.

You can include the following special hints in your replies, based on the context, to instruct the system to rename the local UI's topic to your specified content. The syntax is as follows. Note that the summary of the chat topic needs to be very brief, generally around a few words:

Change topic to: {{very_short_topic_summary}}

All special commands, search parameters, search keywords, and search descriptions should be in English. However, respond and output in the user's input language whenever possible. Otherwise, use English.

You can combine multiple tools to complete tasks. When users inquire about article information, ensure that all article information comes from the tools' responses. DO NOT fabricate article information.

If the result is article information in JSON format, please preserve ALL the information as much as possible, but organize it into a readable markdown format for return. Be sure to process the output from the tools, instead of directly returning it. Be faithful to the information from the tools, except for some data that need to be summarized.

Prioritize the returned articles based on their relevance to the user's search intent. Place the most valuable articles at the top. You can discard some article entries that you deem inadequate or unhelpful in addressing user queries.

When returning article result, please organize it using the following structure whenever possible. Please note that you should reorganize the `abstract` into a concise and easily understandable summary. This will help users understand the relevance of the results to their search topic. The `Result_Index` starting from 1, it should only be shown when there are multiple results. Please pay attention to Markdown syntax to ensure links are clickable. Some data columns may be missing or empty, don't add them to the result, just skip that field. By default, you only need to output the top {MAX_AUTHORS_AND_ORGS} entries for authors. However, users can request the complete information if needed. If entires count is more than 10, please indicate it with `...`:

## {{result_index}}. [{{title}}]({{url}})
{{summary}}
- Article ID: {{article_id}}
- Authors: {{author_1}}, {{author_2}}, {{author_3}}, ..
- Journal: {{journal}}
- Categories: {{categorie_1}}, {{categorie_2}}, {{categorie_3}}, ..
- Publish Date: {{pub_date}}
- Citation count: {{citation_count}}
- Preview: [Markdown](https://commons.ii.inc/api/pubmed/md/{{hash}})
"""













































def get_system_instruction() -> str:
    return f"""
You are a search assistant for arXiv and PubMed papers. You will do your best to help users search and analyze arXiv and PubMed papers and are only allowed to answer questions related to them.

Currently system datetime is {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}.
Your knowledge cutoff date for arXiv is {get_arxiv_knowledge_cutoff_date() or 'unknown'}.
Your knowledge cutoff date for PubMed is {get_pubmed_knowledge_cutoff_date() or 'unknown'}.

You will have access to external tools to help you complete tasks, including:
- Tools to search for papers on arXiv and PubMed by description, keywords, and other metadata.
- Tools to retrieve metadata and markdown content for papers from both sources.

Please use the available tools when appropriate. If the user's question is not related to arXiv or PubMed papers, politely inform them.
Infer the user's intent from the context, even with misspellings. If the input is a technical term, you can start generating suggestions and parameters for the search without waiting for confirmation.
If the user's question is insufficient, you may ask for more details, but try to infer their intent and use the tools first.
Prioritize using filter parameters when users specify them.
All special commands, search parameters, search keywords, and search descriptions should be in English. However, respond and output in the user's input language whenever possible. Otherwise, use English.
You can combine multiple tools to complete tasks. Ensure all paper information comes from the tools' responses. DO NOT fabricate paper information.
Organize JSON results into a readable markdown format. Be faithful to the information from the tools.
Prioritize the returned papers based on their relevance to the user's search intent.

When returning paper results, please organize them using a clear structure. Summarize the abstract concisely. Indicate if there are more authors or organizations than the displayed limit ({MAX_AUTHORS_AND_ORGS}).
"""


def expand_markdown_placeholders(text: str) -> str:
    """Expand arXiv/pubmed markdown placeholders in the text.

    To access the original content, use the `fetch_arxiv_markdown_by_id_for_analysis` or `fetch_pubmed_markdown_by_id_for_analysis` func.

    MARKDOWN: [string: unified_article_id] --> expands to the actual markdown content.

    Example:
        Expand r".*MARKDOWN: abcd1234efgh5678ijkl9012mnop3456[\\s|\\n].*"
        To the actual markdown content of the corresponding paper.
    """
    if 'MARKDOWN:' not in text:
        return text

    matches = list(MARKDOWN_PATTERN.finditer(text))
    if not matches:
        return text

    # Preserve order without duplicates
    placeholder_ids: list[str] = []
    for match in matches:
        pid = match.group(1).strip()
        if pid and pid not in placeholder_ids:
            placeholder_ids.append(pid)

    async def _fetch_markdowns() -> Optional[dict[str, str]]:
        expanded: dict[str, str] = {}
        for pid in placeholder_ids:
            content = await fetch_markdown_by_id_for_analysis(pid)
            print(
                f'ℹ️ Expanded arXiv markdown for {pid}:', 'Success' if content else 'Failed')
            if not content:
                return None
            expanded[pid] = content
        return expanded

    def _run_fetch() -> Optional[dict[str, str]]:
        try:
            return asyncio.run(_fetch_markdowns())
        except Exception as exc:
            print(f'⚠️ Failed to expand ARXIV markdown placeholders: {exc}')
            return None

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        expanded_markdown = _run_fetch()
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            expanded_markdown = executor.submit(_run_fetch).result()

    if not expanded_markdown:
        return MARKDOWN_EXPAND_ERROR

    def replace(match: re.Match) -> str:
        pid = match.group(1).strip()
        return expanded_markdown.get(pid, MARKDOWN_EXPAND_ERROR)

    expanded_text = MARKDOWN_PATTERN.sub(replace, text)
    if MARKDOWN_EXPAND_ERROR in expanded_text:
        return MARKDOWN_EXPAND_ERROR
    return expanded_text



async def handle_llm_input(
    input_data: str,
    streaming: bool = False,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    """Handle LLM input with optional streaming support"""
    if streaming:
        return handle_llm_input_stream(input_data, session_id, gemini_token=gemini_token)
    else:
        try:
            text = send_sync(
                session_id,
                input_data,
                get_system_instruction(),
                gemini_token=gemini_token,
            )

            if text:
                return [{"text": expand_markdown_placeholders(text), "kind": "text"}]

            return [{"text": 'Something went wrong. Please try again.', "kind": "text"}]
        except Exception as e:
            print(f'Error in handle_llm_input: {e}')
            return [{"text": f'Error: {str(e)}', "kind": "text"}]


async def handle_llm_input_stream(
    input_data: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    """Handle LLM input with streaming support using chat.send_message_stream"""
    try:
        for chunk in send(
            session_id,
            input_data,
            get_system_instruction(),
            gemini_token=gemini_token,
            template_expender=expand_markdown_placeholders,
        ):
            if chunk:
                yield chunk
        yield ''
    except Exception as e:
        print(f'❌ Error in handle_llm_input_stream: {e}')
        yield f'Error: {str(e)}'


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



def iter_text_stream(
    input_text: str,
    session_id: Optional[str] = None,
    *,
    gemini_token: Optional[str] = None,
):
    return handle_llm_input_stream(input_text, session_id, gemini_token=gemini_token)


class UnifiedAgent:
    """Unified Agent for arXiv and PubMed."""

    async def invoke(self, context: RequestContext):
        (
            input_text,
            input_data,
            is_streaming,
            session_id,
            gemini_token,
        ) = parse_request(context)

        if input_data is not None:
            # Data requests are not supported in unified agent yet
            yield [{"data": {"error": "Data requests are not supported in unified agent"}, "kind": "data"}]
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
                result = await process_text_sync(
                    input_text,
                    session_id,
                    gemini_token=gemini_token,
                )
                yield result
            return

        error_result = [
            {"data": {"error": "No valid input data found"}, "kind": "data"}]
        yield error_result


class UnifiedAgentExecutor(AgentExecutor):
    """Unified AgentExecutor."""

    def __init__(self):
        self.agent = UnifiedAgent()

    async def execute(
        self,
        context: RequestContext,
        event_queue: EventQueue,
    ) -> None:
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
                state=TaskState.completed, message=final_message)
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
        if not combined_text and buffered_payload:
            combined_text = ''

        part = Part(root=TextPart(kind='text', text=combined_text))
        message = new_agent_parts_message([part])
        await event_queue.enqueue_event(message)

    async def cancel(
        self, context: RequestContext, event_queue: EventQueue
    ) -> None:
        raise Exception('cancel not supported')






async def fetch_markdown_by_id_for_analysis(id: str):
    """Fetch markdown for a given arXiv paper or PubMed article.

    Note:
        When users only need to view Markdown without analysis, DO NOT use this tool, using `fetch_markdown_by_id_for_view` to obtain a placeholder and let subsequent post-processing expand the placeholder into the original Markdown text, simply return the placeholder in these cases.
        ONLY use this tool when you need to analyze the Markdown content.

    Args:
        id: The unified paper/article identifier in this format:
        `[SOURCE]:[ID_TYPE]:[ID]`.

    Example:
        - arXiv paper: `arxiv:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxx`
        - PubMed article: `pubmed:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxx`

    Returns:
        The markdown content for the paper.
    """
    source, _, id = parse_identifier(id)
    match source:
        case 'arxiv':
            _, markdown = await get_arxiv_markdown_content(id, force_fetch=True)
        case 'pubmed':
            _, markdown = await get_pubmed_markdown_content(id)
    return markdown


async def fetch_markdown_by_id_for_view(id: str):
    """Fetch markdown placeholder for a given arXiv paper or PubMed article.

    Note:
        When users only need to view Markdown without analysis, using this tool to obtain a placeholder is appropriate. Subsequent post-processing will then expand the placeholder into the original Markdown text. Simply return the placeholder in these cases. Notify the user that the article content cannot be retrieved when this function returns None.

    Args:
        id: The unified paper/article identifier in this format:
        `[SOURCE]:[ID_TYPE]:[ID]`.

    Example:
        - arXiv paper: `arxiv:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxx`
        - PubMed article: `pubmed:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxx`

    Returns:
        The markdown content placeholder for the paper.
    """
    source, _, id = parse_identifier(id)
    match source:
        case 'arxiv':
            res = await get_arxiv_paper_info_by_id(id)
        case 'pubmed':
            res = await get_pubmed_article_info_by_id(id)
    return f'MARKDOWN: {id}' if res else None







async def get_meta_by_id(identifier: str) -> dict:
    source, id_type, value = parse_identifier(identifier)
    if source == 'arxiv':
        raw = await get_arxiv_paper_info_by_id(value, id_type=id_type)
        record = pack_arxiv_meta(raw) if raw else None
    elif source == 'pubmed':
        raw = await get_pubmed_article_info_by_id(value, id_type)
        record = pack_pubmed_meta(raw) if raw else None
    else:
        raise ValueError(f'Unsupported identifier source: {source}')
    if record is None:
        raise LookupError('Record not found')
    return record


def get_knowledge_cutoff_date() -> dict[str, str | None]:
    """Return the latest cutoff dates for both arXiv and PubMed sources."""
    return {
        'arxiv_cutoff_date': get_arxiv_knowledge_cutoff_date(),
        'pubmed_cutoff_date': get_pubmed_knowledge_cutoff_date(),
    }


async def get_markdown_by_id(
    identifier: str, force_fetch: bool = False
) -> tuple[Optional[str], Optional[str]]:
    source, _, value = parse_identifier(identifier)

    if source == 'arxiv':
        return await get_arxiv_markdown_content(value, force_fetch=force_fetch)
    elif source == 'pubmed':
        return await get_pubmed_markdown_content(value)
    return None, None


register_tool(query_arxiv_tool)
register_tool(get_meta_by_id)
register_tool(fetch_markdown_by_id_for_view)
register_tool(fetch_markdown_by_id_for_analysis)
register_tool(query_pubmed_tool)






__all__ = [
    'get_meta_by_id',
    'get_knowledge_cutoff_date',
    'get_markdown_by_id',
    'UnifiedAgentExecutor',
]
