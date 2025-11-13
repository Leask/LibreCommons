from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import re
from uuid import uuid4

from typing import Literal, Optional, Union

from ._arxiv import (
    get_paper_info_by_id as get_arxiv_paper_info_by_id,
    get_knowledge_cutoff_date as _get_arxiv_knowledge_cutoff,
    get_arxiv_markdown_content,
    query_arxiv_tool,
    get_arxiv_meta_by_paper_id_or_hash,
    fetch_arxiv_markdown_by_paper_id_or_hash_for_view,
    fetch_arxiv_markdown_by_paper_id_or_hash_for_analysis,
    expand_markdown_placeholders as expand_arxiv_markdown_placeholders,
)
from ._pubmed import (
    get_article_info_by_id as get_pubmed_article_info_by_id,
    get_pubmed_knowledge_cutoff_date as _get_pubmed_knowledge_cutoff,
    get_pubmed_markdown_content,
    query_pubmed_tool,
    get_article_info_by_id as get_pubmed_article_info_by_id,
    fetch_pubmed_markdown_by_id_for_view,
    fetch_pubmed_markdown_by_id_for_analysis,
    expand_markdown_placeholders as expand_pubmed_markdown_placeholders,
)

from .shared import (
    MAX_DISTANCE, MAX_SCORE, MAX_AUTHORS_AND_ORGS, parse_request, unaccent,
    url_exists, download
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
You are a search assistant for arXiv and PubMed papers. You will do your best to help users search and analyze arXiv and PubMed papers and are only allowed to answer questions related to them.

Currently system datetime is {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}.
Your knowledge cutoff date for arXiv is {_get_arxiv_knowledge_cutoff() or 'unknown'}.
Your knowledge cutoff date for PubMed is {_get_pubmed_knowledge_cutoff() or 'unknown'}.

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
    text = expand_arxiv_markdown_placeholders(text)
    text = expand_pubmed_markdown_placeholders(text)
    return text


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
    """Process text input in non-streaming mode and return list payload."""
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
    """Return async iterator over streaming chunks for text input."""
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


register_tool(query_arxiv_tool)
register_tool(get_arxiv_meta_by_paper_id_or_hash)
register_tool(fetch_arxiv_markdown_by_paper_id_or_hash_for_view)
register_tool(fetch_arxiv_markdown_by_paper_id_or_hash_for_analysis)
register_tool(query_pubmed_tool)
register_tool(get_pubmed_article_info_by_id)
register_tool(fetch_pubmed_markdown_by_id_for_view)
register_tool(fetch_pubmed_markdown_by_id_for_analysis)


def _format_arxiv_pub_date(pub_date_year_month: Optional[int]) -> str:
    if not pub_date_year_month:
        return "0000-00-00"
    try:
        digits = f"{int(pub_date_year_month):06d}"
        year = digits[:4]
        month = digits[4:6]
        return f"{year}-{month}-00"
    except Exception:
        return "0000-00-00"


def _format_pubmed_pub_date(meta: dict) -> str:
    first_day = meta.get('pub_date_first_day')
    if first_day:
        return first_day
    pub_date_year_month = meta.get('pub_date_year_month')
    if pub_date_year_month:
        digits = f"{int(pub_date_year_month):06d}"
        return f"{digits[:4]}-{digits[4:6]}-00"
    pub_date_year = meta.get('pub_date_year')
    if pub_date_year:
        return f"{int(pub_date_year):04d}-00-00"
    return None


def _public_base_url() -> str:
    base = os.getenv('NEXT_PUBLIC_BASE_URL') or 'http://127.0.0.1:8080'
    return base.rstrip('/')


IdentifierSource = Literal['arxiv', 'pubmed']
IdentifierType = Literal[
    'id',
    'hash',
    'paper_id',
    'uuid',
    'pmid',
    'pmcid',
    'doi',
]


def _parse_identifier(identifier: str) -> tuple[IdentifierSource, IdentifierType, str]:
    if not identifier:
        raise ValueError('Identifier must be non-empty')
    parts = identifier.split(':', 2)
    if len(parts) != 3:
        raise ValueError('Identifier must follow source:id_type:value format')
    source, id_type, value = parts
    source = source.lower()
    id_type = id_type.lower()
    value = value.strip()
    if not value:
        raise ValueError('Identifier value must be non-empty')
    if source == 'arxiv':
        valid_types = ['hash', 'id', 'paper_id']
    elif source == 'pubmed':
        valid_types = ['id', 'pmid', 'pmcid', 'uuid', 'doi']
    else:
        raise ValueError(f'Unsupported identifier source: {source}')
    if id_type not in valid_types:
        raise ValueError(
            f'Unsupported identifier type {id_type!r} for source {source!r}'
        )
    return source, id_type, value


def pack_arxiv_meta(meta: dict) -> dict:
    hash_value = meta.get('hash') or ''
    paper_id = meta.get('paper_id') or ''
    url_source = f"https://arxiv.org/abs/{paper_id}" if paper_id else ''
    url_ii = f"https://commons.ii.inc/paper/{paper_id}" if paper_id else ''
    base_url = _public_base_url()
    url_markdown = f"{base_url}/api/arxiv/markdown/{hash_value}" if hash_value else ''
    return {
        'id': f'arxiv:hash:{hash_value}' if hash_value else '',
        'doi': meta.get('doi') or '',
        'title': meta.get('title') or '',
        'abstract': meta.get('abstract') or '',
        'introduction': meta.get('introduction') or '',
        'authors': meta.get('authors') or [],
        'organizations': meta.get('organizations') or [],
        'categories': meta.get('categories') or [],
        'pub_date': _format_arxiv_pub_date(meta.get('pub_date_year_month')),
        'journal': meta.get('journal_ref') or '',
        'license': meta.get('license') or '',
        'reference_count': meta.get('citation_count') or 0,
        'url_ii': url_ii,
        'url_source': url_source,
        'url_markdown': url_markdown,
        'extended': {
            '_id': meta.get('id') or 0,
            'hash': hash_value,
            'paper_id': paper_id,
            'submitter': meta.get('submitter') or [],
            'report_no': meta.get('report_no') or '',
            'versions': meta.get('versions') or [],
            'url_pdf': meta.get('url') or '',
            'comments': meta.get('comments') or '',
        },
    }


def pack_pubmed_meta(meta: dict) -> dict:
    hash_value = meta.get('hash') or ''
    url_source = meta.get('url') or ''
    url_ii = f"https://commons.ii.inc/article/{hash_value}" if hash_value else ''
    base_url = _public_base_url()
    url_markdown = f"{base_url}/api/pubmed/markdown/{hash_value}" if hash_value else ''
    return {
        'id': f'pubmed:hash:{hash_value}' if hash_value else '',
        'doi': meta.get('doi') or '',
        'title': meta.get('title') or '',
        'abstract': meta.get('abstract') or '',
        'introduction': meta.get('introduction') or '',
        'authors': meta.get('authors') or [],
        'organizations': [],
        'categories': meta.get('categories') or [],
        'pub_date': _format_pubmed_pub_date(meta),
        'journal': meta.get('journal') or '',
        'license': '',
        'reference_count': meta.get('citation_count') or 0,
        'url_ii': url_ii,
        'url_source': url_source,
        'url_markdown': url_markdown,
        'extended': {
            '_id': str(meta.get('id') or ''),
            'hash': hash_value,
            'pmid': meta.get('pmid') or '',
            'pmcid': meta.get('pmcid') or '',
        },
    }


async def get_meta_by_id(identifier: str) -> dict:
    source, id_type, value = _parse_identifier(identifier)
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
        'arxiv_cutoff_date': _get_arxiv_knowledge_cutoff(),
        'pubmed_cutoff_date': _get_pubmed_knowledge_cutoff(),
    }


async def get_markdown_by_id(
    identifier: str, force_fetch: bool = False
) -> tuple[Optional[str], Optional[str]]:
    source, _, value = _parse_identifier(identifier)
    if source == 'arxiv':
        return await get_arxiv_markdown_content(value, force_fetch=force_fetch)
    elif source == 'pubmed':
        return await get_pubmed_markdown_content(value)
    return None, None


__all__ = [
    'get_meta_by_id',
    'get_knowledge_cutoff_date',
    'get_markdown_by_id',
    'UnifiedAgentExecutor',
]
