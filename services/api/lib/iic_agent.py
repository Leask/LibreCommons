import asyncio
import json
import random
import re
from typing import Any, Dict, List, Optional

from .agent import register_tool, send, send_text
from .db import execute_query_async, escape_bm25_query_simple
from .text import chunk
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.utils.message import new_agent_parts_message
from datetime import datetime
from uuid import uuid4

from ._arxiv import (
    get_arxiv_paper_info_by_id,
    get_arxiv_knowledge_cutoff_date,
    get_arxiv_markdown_content,
    query_arxiv_tool,
    query_arxiv,
)

from ._pubmed import (
    get_pubmed_article_info_by_id,
    get_pubmed_knowledge_cutoff_date,
    get_pubmed_markdown_content,
    query_pubmed_tool,
    query_pubmed,
)

from ._policy_ca import (
    get_policy_ca_knowledge_cutoff_date,
    get_policy_ca_markdown_content,
    get_policy_ca_meta_by_id,
    query_policy_ca,
    query_policy_ca_chunks_in_document,
    query_policy_ca_tool,
)

from .shared import (
    MAX_RESULTS,
    MAX_AUTHORS_AND_ORGS,
    parse_identifier,
    parse_request,
    text_encode,
    generate_markdown_preview,
)

from a2a.types import (
    Message, Part, Role, TaskState, TaskStatus, TaskStatusUpdateEvent, TextPart,
)

MARKDOWN_PATTERN = re.compile(r'MARKDOWN:\s*([A-Za-z0-9\.\_\-\:]+)')
MARKDOWN_EXPAND_ERROR = "Sorry, I can't retrieve the paper content right now. Please try again later."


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

Time-intent handling rules:
- Treat phrases such as `latest`, `newest`, `most recent`, `recent`, `current`, `up-to-date`, `new papers`, `最近`, `最新`, `近期`, `近年`, `近几个月`, and similar expressions as explicit recency intent.
- When the user expresses recency intent, do not rely on topical relevance alone. Use the search tool's supported `date_range_start` / `date_range_end` fields whenever available, and increase `date_weight` so newer documents are ranked ahead of older classic papers.
- Default recency heuristics: `latest` / `newest` / `most recent` / `current` should start with a narrow recent window near the corpus cutoff, usually the last 3 months for research corpora. `recent` should usually start with the last 12 months. `this year`, `last year`, `past N months`, and `past N years` should be mapped directly to explicit date ranges.
- If a narrow recent window returns too few useful results, widen the date range gradually, but keep recency prioritized in ranking and explain the expansion if needed.
- For recency-focused requests, reduce reliance on citation/reference popularity. Do not present older highly cited papers as `latest` unless the search tools fail to find enough newer matches, and if that happens, say so clearly.
- If the user asks for the latest documents in our database or corpus, prioritize the internal corpus tools first. Use `google_search` only as a supplement, not as the primary source of truth for what is already in the database.
- If the user clearly asks for historical, classic, foundational, seminal, or older literature, you may widen the date range or lower the emphasis on recency.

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


# --8<-- [start:ArxivAgent]
class IICAgent:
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
            result = await process_data_request(input_data)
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
                result = await process_text_request(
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
class IICAgentExecutor(AgentExecutor):
    """II-commons AgentExecutor."""

    def __init__(self):
        self.agent = IICAgent()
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
        message = new_agent_parts_message(
            [part],
            context_id=context_id,
            task_id=task_id,
        )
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
            return [{"text": expanded_text, "kind": "text"}]
        return [{"text": 'Something went wrong. Please try again.', "kind": "text"}]
    except Exception as e:
        print(f'Error in handle_llm_input: {e}')
        return [{"text": f'Error: {str(e)}', "kind": "text"}]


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
    except Exception as e:
        print(f'❌ Error in handle_llm_input_stream: {e}')
        yield f'Error: {str(e)}'


async def handle_data_input(input_data: dict):
    method = input_data.get('method')
    if not method:
        return [{"data": {"error": "Missing required field: method"}, "kind": "data"}]
    params = input_data.get('params', {})
    if not isinstance(params, dict):
        return [{"data": {"error": "Field 'params' must be a dictionary"}, "kind": "data"}]
    try:
        match method:
            case 'query_arxiv_papers':
                topic = params.get('topic', '').strip()
                if not topic:
                    return [{"data": {"error": "Missing required field in params: topic"}, "kind": "data"}]
                try:
                    max_results = int(params.get('max_results', MAX_RESULTS))
                except (ValueError, TypeError):
                    return [{"data": {"error": "Parameter 'max_results' must be an integer"}, "kind": "data"}]
                # Make sure your function accepts this
                result = await query_arxiv(topic, max_results=max_results)
                return [{"data": {"documents": result}, "kind": "data"}]
            case 'query_pubmed_articles':
                topic = params.get("topic", "").strip()
                if not topic:
                    return [{"data": {"error": "Missing required field in params: topic"}, "kind": "data"}]
                try:
                    max_results = int(params.get("max_results", MAX_RESULTS))
                except (ValueError, TypeError):
                    return [{"data": {"error": "Parameter 'max_results' must be an integer"}, "kind": "data"}]
                result = await query_pubmed(topic, max_results=max_results)
                return [{"data": {"documents": result}, "kind": "data"}]
            case 'query_policy_ca_documents':
                topic = params.get('topic', '').strip()
                if not topic:
                    return [{"data": {"error": "Missing required field in params: topic"}, "kind": "data"}]
                try:
                    max_results = int(params.get('max_results', MAX_RESULTS))
                except (ValueError, TypeError):
                    return [{"data": {"error": "Parameter 'max_results' must be an integer"}, "kind": "data"}]
                result = await query_policy_ca(topic, max_results=max_results)
                return [{"data": {"documents": result}, "kind": "data"}]
            case 'get_document_meta':
                document_id = params.get('id', '').strip()
                if not document_id:
                    return [{"data": {"error": "Missing required field in params: document id"}, "kind": "data"}]
                result = await get_meta_by_id(document_id)
                return [{
                    "data": {"metadata": result} if result else {"error": f"Document not found: {document_id}"},
                    "kind": "data"
                }]
            case 'get_document_markdown':
                document_id = params.get('id', '').strip()
                if not document_id:
                    return [{"data": {"error": "Missing required field in params: document id"}, "kind": "data"}]
                result = await fetch_markdown_by_id_for_analysis(document_id)
                return [{
                    "data": {"markdown": result} if result else {"error": f"Document not found: {document_id}"},
                    "kind": "data"
                }]
            case 'query_document_chunks':
                document_id = params.get('id', '').strip()
                topic_or_keyword = params.get('topic_or_keyword', '').strip()
                if not document_id:
                    return [{"data": {"error": "Missing required field in params: document id"}, "kind": "data"}]
                if not topic_or_keyword:
                    return [{"data": {"error": "Missing required field in params: topic_or_keyword"}, "kind": "data"}]
                try:
                    limit = int(params.get('limit', 3))
                except (ValueError, TypeError):
                    return [{"data": {"error": "Parameter 'limit' must be an integer"}, "kind": "data"}]
                if limit <= 0:
                    return [{"data": {"error": "Parameter 'limit' must be greater than 0"}, "kind": "data"}]
                result = await query_chunks_in_document(
                    document_id,
                    topic_or_keyword,
                    limit=limit,
                )
                return [{
                    "data": {"chunks": result},
                    "kind": "data"
                }]
        return [{"data": {"error": f"Unknown method: {method}"}, "kind": "data"}]
    except Exception as e:
        return [{"data": {"error": f"Execution failed: {str(e)}"}, "kind": "data"}]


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
    return handle_llm_input_stream(input_text, session_id, gemini_token=gemini_token)


async def fetch_markdown_by_id_for_analysis(id: str):
    """Fetch markdown for a supported document source.

    Note:
        When users only need to view Markdown without analysis, DO NOT use this tool, using `fetch_markdown_by_id_for_view` to obtain a placeholder and let subsequent post-processing expand the placeholder into the original Markdown text, simply return the placeholder in these cases.
        ONLY use this tool when you need to analyze the Markdown content.

    Args:
        id: The unified document identifier in this format:
        `[SOURCE]:[ID_TYPE]:[ID]`.

    Example:
        - ID for arXiv paper: `arxiv:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`
        - ID for PubMed article: `pubmed:hash:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - ID for policy document:
          `policy_ca:doc_text_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - ID for policy chunk:
          `policy_ca:chunk_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`

    Returns:
        The markdown content for the target document.
    """
    _, markdown = await get_markdown_by_id(id, force_fetch=True)
    return markdown


async def fetch_markdown_by_id_for_view(id: str):
    """Fetch markdown placeholder for a supported document source.

    Note:
        When users only need to view Markdown without analysis, using this tool
        to obtain a placeholder is appropriate. Subsequent post-processing
        will then expand the placeholder into the original Markdown text.
        Simply return the placeholder in these cases. Notify the user that
        document content cannot be retrieved when this function returns None.

    Args:
        id: The unified document identifier in this format:
        `[SOURCE]:[ID_TYPE]:[ID]`.

    Example:
        - ID for arXiv paper: `arxiv:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`
        - ID for PubMed article: `pubmed:hash:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - ID for policy document:
          `policy_ca:doc_text_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - ID for policy chunk:
          `policy_ca:chunk_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`

    Returns:
        The markdown content placeholder for the target document.
    """
    res = await get_meta_by_id(id)
    return f'MARKDOWN: {res["id"]}' if res else None


async def expand_markdown_placeholders(text: str) -> str:
    """Expand markdown placeholders for all supported sources.
    MARKDOWN: [string: unified_id] --> expands to the actual markdown content.
    """
    if 'MARKDOWN:' not in text:
        return text
    matches = list(MARKDOWN_PATTERN.finditer(text))
    if not matches:
        return text

    placeholder_ids: list[str] = []
    for match in matches:
        pid = match.group(1).strip()
        if pid and pid not in placeholder_ids:
            placeholder_ids.append(pid)

    expanded_markdown: dict[str, str] = {}
    for pid in placeholder_ids:
        try:
            content = await fetch_markdown_by_id_for_analysis(pid)
        except Exception as exc:
            print(f'⚠️ Failed to expand markdown placeholder {pid}: {exc}')
            return MARKDOWN_EXPAND_ERROR

        print(
            f'ℹ️ Expanded markdown for {pid}:',
            'Success' if content else 'Failed',
        )
        if not content:
            return MARKDOWN_EXPAND_ERROR
        expanded_markdown[pid] = content

    def replace(match: re.Match) -> str:
        pid = match.group(1).strip()
        return expanded_markdown.get(pid, MARKDOWN_EXPAND_ERROR)

    expanded_text = MARKDOWN_PATTERN.sub(replace, text)
    if MARKDOWN_EXPAND_ERROR in expanded_text:
        return MARKDOWN_EXPAND_ERROR
    return expanded_text


async def get_meta_by_id(id: str) -> dict:
    """Fetch document meta for a given supported source document.

    Args:
        id: The unified document identifier in this format:
        `[SOURCE]:[ID_TYPE]:[ID]`.

    Example:
        - ID for arXiv paper: `arxiv:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`
        - ID for PubMed article: `pubmed:hash:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - ID for policy document: `policy_ca:doc_text_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - ID for policy chunk: `policy_ca:chunk_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`

    Returns:
        The structured metadata for the target document.
    """
    source, _, _ = parse_identifier(id)
    if source == 'arxiv':
        record = await get_arxiv_paper_info_by_id(id)
    elif source == 'pubmed':
        record = await get_pubmed_article_info_by_id(id)
    elif source == 'policy_ca':
        record = await get_policy_ca_meta_by_id(id)
    else:
        raise ValueError(f'Unsupported identifier source: {source}')
    if record is None:
        raise LookupError('Record not found')
    return record


async def get_knowledge_cutoff_date() -> dict[str, str | None]:
    """Return the latest cutoff dates for all supported sources."""
    arxiv_cutoff, pubmed_cutoff, policy_cutoff = await asyncio.gather(
        get_arxiv_knowledge_cutoff_date(),
        get_pubmed_knowledge_cutoff_date(),
        get_policy_ca_knowledge_cutoff_date(),
    )
    return {
        'arxiv_cutoff_date': arxiv_cutoff,
        'pubmed_cutoff_date': pubmed_cutoff,
        'policy_ca_cutoff_date': policy_cutoff,
    }


async def get_markdown_by_id(
    identifier: str, force_fetch: bool = False, fast: bool = False
) -> tuple[Optional[str], Optional[str]]:
    source, _, _ = parse_identifier(identifier)
    if source == 'arxiv':
        return await get_arxiv_markdown_content(
            identifier, force_fetch=force_fetch, fast=fast)
    elif source == 'pubmed':
        return await get_pubmed_markdown_content(
            identifier, force_fetch=force_fetch, fast=fast)
    elif source == 'policy_ca':
        return await get_policy_ca_markdown_content(
            identifier, force_fetch=force_fetch, fast=fast)
    return None, None


async def get_preview_by_id(identifier: str, refresh: bool = False) -> Optional[str]:
    try:
        _, markdown = await get_markdown_by_id(identifier, fast=True)
        if not markdown:
            raise ValueError(f"Markdown not found for {identifier}")
        return await generate_markdown_preview(markdown, refresh=refresh)
    except Exception as e:
        print(f"Error generating preview for {identifier}: {e}")
        return 'https://webstatics.ii.inc/OGImages/OGImage-Commons.png'


async def get_chunks_ready(document_id: str, dry_run: bool = False) -> bool:
    """Ensure document chunks are ready in the database.

    1. Check if chunks exist for the document_id.
    2. If not, fetch markdown, chunk it, and insert into DB.
    """
    # 1% chance to clean up old chunks (older than 3 years)
    if random.random() < 0.01 and not dry_run:
        await execute_query_async(
            "DELETE FROM ts_document_chunks WHERE updated_at < NOW() - INTERVAL '5 years'")

    parse_identifier(document_id)
    # 1. Check if chunks exist
    sql_check = "SELECT 1 FROM ts_document_chunks WHERE document_id = %s LIMIT 1"
    rows = await execute_query_async(sql_check, (document_id,))
    if rows and not dry_run:
        return True

    # 2. Fetch markdown
    markdown = await fetch_markdown_by_id_for_analysis(document_id)
    if not markdown:
        raise Exception("Document analysis failed")

    # 3. Chunk content
    chunks = chunk(markdown)

    # 4. Insert chunks
    if not chunks:
        raise Exception("Document chunking failed: No chunks produced")

    # 5. Compute embeddings

    # Batch processing for embeddings
    BATCH_SIZE = 3
    embeddings = []

    for i in range(0, len(chunks), BATCH_SIZE):
        batch = chunks[i:i + BATCH_SIZE]
        batch_embeddings = await text_encode(batch)
        if not batch_embeddings:
            raise Exception(f"Failed to compute embeddings for batch {i}")
        embeddings.extend(batch_embeddings)

    if len(embeddings) != len(chunks):
        raise Exception(
            f"Embedding count mismatch: {len(embeddings)} vs {len(chunks)}")

    # 6. Prepare batch insert
    # Table: id (auto), document_id, chunk_id, content, vector
    values_list = []
    placeholders = []
    for i, (content, vector) in enumerate(zip(chunks, embeddings)):
        placeholders.append("(%s, %s, %s, %s)")
        # Convert vector to list/string format compatible with pgvector/halfvec if needed
        # psycopg2 usually handles lists for array types, but for halfvec we might need to check
        # Assuming the driver handles list -> vector conversion
        values_list.extend([document_id, i, content, vector])

    sql_insert = f"""
        INSERT INTO ts_document_chunks (document_id, chunk_id, content, vector)
        VALUES {','.join(placeholders)}
        ON CONFLICT (document_id, chunk_id)
        DO UPDATE SET content = EXCLUDED.content, vector = EXCLUDED.vector, updated_at = NOW()
    """

    if dry_run:
        print(
            f"[DRY RUN] Plan to execute SQL check: {sql_check} with params {(document_id,)}")
        print(
            f"[DRY RUN] Plan to execute SQL insert: {sql_insert[:200]}... (truncated) with {len(values_list)} values")
    else:
        await execute_query_async(sql_insert, tuple(values_list))

    return True


async def query_chunks_in_document(document_id: str, topic_or_keyword: str, limit: int = 3) -> List[str]:
    """Query document chunks by topic description or keyword.

    Note:
        Use this tool to search within a specific document.
        It takes a document ID and a topic/keyword, then returns
        the most relevant chunks from that document.

    Args:
        document_id: The unified document identifier in this format: `[SOURCE]:[ID_TYPE]:[ID]`.
        topic_or_keyword: The topic description or keyword to search for.
        limit: Max number of chunks to return (optional, default 3).

    Example:
        - document_id for arXiv paper: `arxiv:hash:xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`
        - document_id for PubMed article: `pubmed:hash:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - document_id for policy document:
          `policy_ca:doc_text_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`
        - document_id for policy chunk:
          `policy_ca:chunk_id:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`

    Returns:
        List of chunk contents.
    """
    source, _, _ = parse_identifier(document_id)
    if source == 'policy_ca':
        return await query_policy_ca_chunks_in_document(
            document_id,
            topic_or_keyword,
            limit=limit,
        )

    resp = await get_chunks_ready(document_id)
    if not resp:
        raise Exception("Error analyzing document.")
    # Compute embedding for the keyword/query
    query_vectors = await text_encode([topic_or_keyword], query=True)
    if not query_vectors or len(query_vectors) == 0:
        raise Exception("Error querying document.")
    query_vector = query_vectors[0]
    sql = """
        SELECT content, (vector <-> %s::vector) as distance
        FROM ts_document_chunks WHERE document_id = %s
        ORDER BY distance ASC LIMIT %s
    """
    rows = await execute_query_async(sql, (query_vector, document_id, limit))
    return [row['content'] for row in rows]

register_tool(query_arxiv_tool)
register_tool(query_pubmed_tool)
register_tool(query_policy_ca_tool)
register_tool(query_chunks_in_document)
register_tool(get_meta_by_id)
register_tool(fetch_markdown_by_id_for_view)
register_tool(fetch_markdown_by_id_for_analysis)

__all__ = [
    'get_meta_by_id',
    'get_knowledge_cutoff_date',
    'get_markdown_by_id',
    'IICAgentExecutor',
]
