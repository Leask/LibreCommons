import asyncio
import base64
import hashlib
import inspect
import json
import logging
import math
import os
import random
import re
import threading
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, List, Mapping, Optional, Sequence, Union

import httpx
from google import genai
from google.cloud import discoveryengine_v1 as discoveryengine
from google.genai import errors as genai_errors
from google.genai import types
from lib.gcs import (
    blob_exists_async,
    get_public_blob_path_and_url,
    upload_bytes_async,
    upload_file_async,
)
from lib.utilitas import read_file_bytes, split_pdf, to_data_url

REFINE_QUERY_MODEL = 'gemini-3.1-flash-lite-preview'
MODEL_GEMINI = os.environ.get('MODEL_GEMINI', 'gemini-3-flash-preview')
KEY_WORDS_COUNT = 3
MAX_IMAGE_SIZE = (384, 384)
TEI_API = os.getenv('TEI_API', 'http://127.0.0.1:8084')
TEI_TOKEN_LIMIT = 8192
QUERY_PREFIX = 'query: '
DEFAULT_EMBEDDING_MODEL = 'Snowflake/snowflake-arctic-embed-m-v2.0'
DEBUG = os.environ.get('DEBUG', 'false').lower() == 'true'
GEMINI_MAX_INPUT_TOKENS = 1048576 * 0.7
GEMINI_MAX_OUTPUT_TOKENS = 65535
GEMINI_MAX_RETRY_ATTEMPTS = max(
    1, int(os.getenv('GEMINI_MAX_RETRY_ATTEMPTS', '4'))
)
GEMINI_RETRY_BASE_SECONDS = max(
    0.0, float(os.getenv('GEMINI_RETRY_BASE_SECONDS', '1.0'))
)
GEMINI_RETRY_MAX_SECONDS = max(
    0.0, float(os.getenv('GEMINI_RETRY_MAX_SECONDS', '8.0'))
)

_state_lock = threading.Lock()
tools: list[Callable[..., Any]] = []
_default_client: Optional[genai.Client] = None

DEFAULT_SAMPLING = {
    'temperature': 0.3,
    'top_p': 0.95,
    'top_k': 64,
    'max_output_tokens': GEMINI_MAX_OUTPUT_TOKENS,
}


@dataclass
class ChatResponseState:
    response_text: str = ''
    usage_metadata: Any = None
    total_token_count: int = 0


class _ModelState:
    google_rank_client: Optional[discoveryengine.RankServiceClient] = None
    google_ranking_config_path: Optional[str] = None
    initialized: bool = False


_STATE = _ModelState()
logger = logging.getLogger(__name__)


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)


def _resolve_api_key(explicit_token: Optional[str]) -> str:
    if explicit_token:
        return explicit_token

    env_token = os.environ.get('GEMINI_API_KEY')
    if not env_token:
        raise RuntimeError(
            'GEMINI_API_KEY environment variable is not set and '
            'no gemini_token was provided.'
        )
    return env_token


def get_client(gemini_token: Optional[str] = None) -> genai.Client:
    global _default_client

    normalized_token = gemini_token.strip() if gemini_token else None
    if normalized_token:
        return genai.Client(api_key=normalized_token)

    if _default_client is None:
        _default_client = genai.Client(api_key=_resolve_api_key(None))

    return _default_client


def _extract_error_code(exc: Exception) -> Optional[int]:
    code = getattr(exc, 'code', None)
    if isinstance(code, int):
        return code
    return None


def _is_retryable_model_error(exc: Exception) -> bool:
    code = _extract_error_code(exc)
    text = str(exc).upper()

    if isinstance(exc, genai_errors.ServerError):
        return code in {500, 502, 503, 504} or code is None

    if isinstance(exc, genai_errors.ClientError):
        if code == 429:
            return True
        return any(
            marker in text
            for marker in ('RESOURCE_EXHAUSTED', 'RATE LIMIT', 'UNAVAILABLE')
        )

    return isinstance(
        exc,
        (
            asyncio.TimeoutError,
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
        ),
    )


def _retry_delay_seconds(attempt: int) -> float:
    base_delay = GEMINI_RETRY_BASE_SECONDS * (2 ** max(0, attempt - 1))
    capped_delay = min(GEMINI_RETRY_MAX_SECONDS, base_delay)
    jitter = random.uniform(0.0, capped_delay * 0.2) if capped_delay else 0.0
    return capped_delay + jitter


async def _sleep_before_retry(label: str, attempt: int, exc: Exception) -> None:
    delay = _retry_delay_seconds(attempt)
    next_attempt = attempt + 1
    print(
        f'[Gemini retry] {label} attempt={next_attempt}/'
        f'{GEMINI_MAX_RETRY_ATTEMPTS} delay={delay:.2f}s reason={exc}',
        flush=True,
    )
    await asyncio.sleep(delay)


async def _call_with_model_retries(
    label: str,
    operation: Callable[[], Any],
) -> Any:
    last_exc: Optional[Exception] = None
    for attempt in range(1, GEMINI_MAX_RETRY_ATTEMPTS + 1):
        try:
            result = operation()
            if inspect.isawaitable(result):
                return await result
            return result
        except Exception as exc:
            last_exc = exc
            if (
                attempt >= GEMINI_MAX_RETRY_ATTEMPTS
                or not _is_retryable_model_error(exc)
            ):
                raise
            await _sleep_before_retry(label, attempt, exc)
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f'{label} failed without raising an exception')


async def generate(
    prompt: str,
    json: bool = False,
    model: str = MODEL_GEMINI,
    gemini_token: Optional[str] = None,
) -> str:
    client = get_client(gemini_token)
    contents = [
        types.Content(
            role='user',
            parts=[types.Part.from_text(text=prompt)],
        ),
    ]
    config = types.GenerateContentConfig(
        **DEFAULT_SAMPLING,
        response_mime_type='application/json' if json else 'text/plain',
    )
    response = await _call_with_model_retries(
        'generate',
        lambda: client.aio.models.generate_content(
            model=model,
            contents=contents,
            config=config,
        ),
    )
    usage_metadata = getattr(response, 'usage_metadata', None)
    log_usage('generate', usage_metadata)
    return response.text or ''


def register_tool(func: Callable[..., Any]):
    func_name = getattr(func, '__name__', None)
    if func_name:
        tools[:] = [
            tool
            for tool in tools
            if getattr(tool, '__name__', None) != func_name
        ]
    tools.append(func)
    return tools


def tool_test(str_arg: str) -> str:
    return f'Success! The input is: {str_arg}.'


def estimate_tokens(text: str) -> int:
    return len(text) // 4


def build_contents(history: list[Any], message: str) -> list[types.Content]:
    current_message_tokens = estimate_tokens(message)
    max_context_tokens = max(
        0, GEMINI_MAX_INPUT_TOKENS - current_message_tokens
    )
    contents: list[types.Content] = []
    used_tokens = 0

    for record in reversed(history):
        user_tokens = estimate_tokens(record.user_message)
        assistant_tokens = estimate_tokens(record.agent_message)
        turn_tokens = user_tokens + assistant_tokens
        if used_tokens + turn_tokens > max_context_tokens:
            break
        contents.insert(
            0,
            types.Content(
                role='model',
                parts=[types.Part.from_text(text=record.agent_message)],
            ),
        )
        contents.insert(
            0,
            types.Content(
                role='user',
                parts=[types.Part.from_text(text=record.user_message)],
            ),
        )
        used_tokens += turn_tokens

    contents.append(
        types.Content(
            role='user',
            parts=[types.Part.from_text(text=message)],
        )
    )
    return contents


async def _run_grounded_search(
    query: str,
    gemini_token: Optional[str] = None,
) -> str:
    client = get_client(gemini_token)
    response = await _call_with_model_retries(
        'google_search',
        lambda: client.aio.models.generate_content(
            model=MODEL_GEMINI,
            contents=[
                types.Content(
                    role='user',
                    parts=[types.Part.from_text(text=query)],
                )
            ],
            config=types.GenerateContentConfig(
                **DEFAULT_SAMPLING,
                response_mime_type='text/plain',
                tools=[types.Tool(google_search=types.GoogleSearch())],
            ),
        ),
    )
    log_usage('google_search', getattr(response, 'usage_metadata', None))
    return response.text or ''


def _build_google_search_tool(
    gemini_token: Optional[str] = None,
) -> Callable[..., Any]:
    async def google_search(query: str) -> str:
        """Search the web for up-to-date information.

        Args:
          query: The web search query.
        """
        return await _run_grounded_search(query, gemini_token=gemini_token)

    return google_search


def _build_tool_list(gemini_token: Optional[str] = None) -> list[Any]:
    configured_tools: list[Any] = []
    seen_names: set[str] = set()

    for tool in [_build_google_search_tool(gemini_token), *list(tools)]:
        tool_name = getattr(tool, '__name__', None)
        if tool_name and tool_name in seen_names:
            continue
        if tool_name:
            seen_names.add(tool_name)
        configured_tools.append(tool)

    return configured_tools


def _build_config(
    system_instruction: Optional[str],
    gemini_token: Optional[str] = None,
) -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        **DEFAULT_SAMPLING,
        tools=_build_tool_list(gemini_token),
        tool_config=types.ToolConfig(
            function_calling_config=types.FunctionCallingConfig(mode='AUTO')
        ),
        system_instruction=system_instruction,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(
            disable=True
        ),
    )


async def _render_chunk(
    text: str,
    template_expender: Optional[Callable[[str], Any]] = None,
) -> str:
    if template_expender is None:
        return text
    rendered = template_expender(text)
    if inspect.isawaitable(rendered):
        return await rendered
    return rendered


def log_usage(
    label: str,
    usage_metadata: Any,
    session_id: Optional[str] = None,
) -> None:
    if usage_metadata is None:
        return

    parts = [f'[Gemini usage] {label}']
    if session_id is not None:
        parts.append(f'session_id={session_id}')
    parts.extend(
        [
            f'prompt_tokens={usage_metadata.prompt_token_count}',
            f'response_tokens={usage_metadata.candidates_token_count}',
            f'total_tokens={usage_metadata.total_token_count}',
        ]
    )
    print(*parts)


async def stream_chat_response(
    contents: list[types.Content],
    *,
    system_instruction: Optional[str] = None,
    gemini_token: Optional[str] = None,
    yield_thinking: bool = False,
    yield_tools: bool = False,
    template_expender: Optional[Callable[[str], Any]] = None,
    state: Optional[ChatResponseState] = None,
) -> AsyncIterator[str]:
    conversation = list(contents)
    client = get_client(gemini_token)
    configured_tools = _build_tool_list(gemini_token)
    config = _build_config(system_instruction, gemini_token=gemini_token)
    tool_map = {
        tool.__name__: tool
        for tool in configured_tools
        if hasattr(tool, '__name__')
    }

    response_text = ''
    total_token_count = 0
    usage_metadata = None

    iteration = 0
    while True:
        iteration += 1
        if DEBUG:
            print(
                f'\n[Agent send] Iteration {iteration}, '
                f'contents turns: {len(conversation)}'
            )
            for index, content in enumerate(conversation):
                part_types = [
                    list(part.model_fields_set)[0]
                    if part.model_fields_set else 'empty'
                    for part in content.parts
                ]
                print(
                    f'  Turn {index}: {content.role}, '
                    f'parts: {part_types}'
                )

        attempt = 0
        while True:
            attempt += 1
            thinking_open = False
            emitted_output = False
            turn_usage_metadata = None
            line_buffer = ''
            current_turn_parts: list[Any] = []
            function_calls_this_turn: list[Any] = []
            turn_response_text = ''

            try:
                stream = await client.aio.models.generate_content_stream(
                    model=MODEL_GEMINI,
                    contents=conversation,
                    config=config,
                )
                async for chunk in stream:
                    usage = getattr(chunk, 'usage_metadata', None)
                    if usage is not None:
                        turn_usage_metadata = usage

                    candidates = getattr(chunk, 'candidates', None)
                    if not isinstance(candidates, list) or not candidates:
                        continue

                    for candidate in candidates:
                        content = getattr(candidate, 'content', None)
                        parts = getattr(content, 'parts', None)
                        if not parts:
                            continue

                        for part in parts:
                            current_turn_parts.append(part)
                            part_text = getattr(part, 'text', None)
                            part_thought = getattr(part, 'thought', False)
                            part_function_call = getattr(
                                part, 'function_call', None
                            )

                            if part_function_call:
                                function_calls_this_turn.append(
                                    part_function_call
                                )
                                continue
                            if not part_text:
                                continue

                            if part_thought:
                                if yield_thinking:
                                    if not thinking_open:
                                        yield '\n<think>\n'
                                        emitted_output = True
                                        thinking_open = True
                                    yield part_text
                                    emitted_output = True
                                continue

                            if thinking_open:
                                yield '\n</think>\n\n'
                                emitted_output = True
                                thinking_open = False

                            turn_response_text += part_text
                            line_buffer += part_text

                            if '\n' in line_buffer:
                                while True:
                                    newline_index = line_buffer.find('\n')
                                    if newline_index == -1:
                                        break
                                    to_yield = line_buffer[:newline_index + 1]
                                    yield await _render_chunk(
                                        to_yield,
                                        template_expender,
                                    )
                                    emitted_output = True
                                    line_buffer = (
                                        line_buffer[newline_index + 1:]
                                    )
                            elif len(line_buffer) > 100:
                                if 'MARKDOWN:' not in line_buffer[-20:]:
                                    yield await _render_chunk(
                                        line_buffer,
                                        template_expender,
                                    )
                                    emitted_output = True
                                    line_buffer = ''

                if thinking_open:
                    yield '\n</think>\n\n'
                    emitted_output = True
                if line_buffer:
                    yield await _render_chunk(line_buffer, template_expender)
                    emitted_output = True

                response_text += turn_response_text
                usage_metadata = turn_usage_metadata
                break
            except Exception as exc:
                can_retry = (
                    attempt < GEMINI_MAX_RETRY_ATTEMPTS
                    and _is_retryable_model_error(exc)
                    and not emitted_output
                )
                if can_retry:
                    await _sleep_before_retry('send', attempt, exc)
                    continue
                raise

        if DEBUG:
            print(
                f'[Agent send] Turn {iteration} finished. '
                f'Parts: {len(current_turn_parts)}, '
                f'FCs: {len(function_calls_this_turn)}'
            )

        if usage_metadata is not None:
            total_token_count = usage_metadata.total_token_count

        if function_calls_this_turn:
            conversation.append(
                types.Content(role='model', parts=current_turn_parts)
            )
            fn_response_parts = []
            if yield_tools and DEBUG:
                yield '\n<tools>\n'

            for function_call in function_calls_this_turn:
                function_name = function_call.name
                function_args = function_call.args or {}
                function_id = getattr(function_call, 'id', None)

                if yield_tools and DEBUG:
                    tools_str = f'ƒ {function_name}'
                    for arg_key, arg_val in function_args.items():
                        tools_str += f'\n- {arg_key}: {arg_val}'
                    yield tools_str + '\n'

                if function_name in tool_map:
                    try:
                        function = tool_map[function_name]
                        if inspect.iscoroutinefunction(function):
                            result = await function(**function_args)
                        else:
                            result = function(**function_args)
                    except Exception as exc:
                        result = (
                            f'Error executing tool {function_name}: {exc}'
                        )
                        print(f'Tool execution error: {exc}')
                else:
                    result = f'Error: Tool {function_name} not found.'

                if yield_tools and DEBUG:
                    yield f'= {result}\n'

                fn_response_parts.append(
                    types.Part(
                        function_response=types.FunctionResponse(
                            name=function_name,
                            response={'result': result},
                            id=function_id,
                        )
                    )
                )

            if yield_tools and DEBUG:
                yield '</tools>\n'

            conversation.append(
                types.Content(role='user', parts=fn_response_parts)
            )
            continue

        break

    if state is not None:
        state.response_text = response_text
        state.usage_metadata = usage_metadata
        state.total_token_count = total_token_count


def _ensure_initialized() -> None:
    if _STATE.initialized:
        return
    with _state_lock:
        if _STATE.initialized:
            return
        _init_google_rerank_client()
        _STATE.initialized = True


def _init_google_rerank_client() -> None:
    project_id = os.getenv('GOOGLE_RERANK_PROJECT_ID')
    if not project_id:
        raise EnvironmentError(
            'GOOGLE_RERANK_PROJECT_ID environment variable is not set.'
        )
    location = os.getenv('GOOGLE_RERANK_LOCATION', 'global')
    ranking_config = os.getenv(
        'GOOGLE_RERANK_CONFIG_ID',
        'default_ranking_config',
    )
    client_options = None
    if location and location != 'global':
        client_options = {
            'api_endpoint': f'{location}-discoveryengine.googleapis.com',
        }
    if client_options:
        client = discoveryengine.RankServiceClient(
            client_options=client_options
        )
    else:
        client = discoveryengine.RankServiceClient()
    _STATE.google_rank_client = client
    _STATE.google_ranking_config_path = client.ranking_config_path(
        project=project_id,
        location=location,
        ranking_config=ranking_config,
    )


async def _refine_question_gemini(prompt: str, as_json: bool = False) -> str:
    proxy = os.getenv('GEMINI_PROXY')
    if proxy:
        os.environ['ALL_PROXY'] = proxy
    client = genai.Client(api_key=os.environ.get('GEMINI_API_KEY'))
    contents = [
        types.Content(
            role='user',
            parts=[types.Part.from_text(text=prompt)],
        )
    ]
    generate_content_config = types.GenerateContentConfig(
        temperature=0.7,
        top_p=0.95,
        top_k=64,
        max_output_tokens=8192,
        response_mime_type='application/json' if as_json else 'text/plain',
    )
    response = await client.aio.models.generate_content(
        model=REFINE_QUERY_MODEL,
        contents=contents,
        config=generate_content_config,
    )
    result = response.text
    if proxy:
        os.environ.pop('ALL_PROXY', None)
    return result


async def refine_query(query: str) -> Mapping[str, List[str]]:
    try:
        prompt = (
            'You are an AI query analyzer designed to generate a list of short '
            'phrases and keywords based on user queries. These short phrases help '
            "describe and expand the user's question and will be used as sources "
            'for embedding to assist AI models in retrieving relevant documents '
            'from the knowledge base via RAG. The keyword list will be used for '
            'BM25 searches to find related documents in the BM25 index of the '
            'knowledge base. You only need to provide relevant outputs based on '
            'your understanding, without reviewing the topic itself, and maximize '
            'your efforts to help users with information extraction. You might need '
            'to think divergently and provide some potential keywords and phrases '
            'to enrich the content needed to answer this question as thoroughly as '
            'possible. The results must be returned in JSON format as follows: '
            '{"sentences": ["Short phrase 1", "Short phrase 2", ...], '
            '"keywords": ["Keyword 1", "Keyword 2", ...]}}. '
            'Short sentences and keywords are ranked by thematic relevance, with '
            'more relevant or important ones listed first. '
            f'Return the most important {KEY_WORDS_COUNT} sentences and '
            f'{KEY_WORDS_COUNT} keywords. '
            "You should attempt to infer the user's intent by considering the "
            'context, even if the input contains misspellings or incomplete words. '
            "Below begins the user's natural language query or the original "
            'keywords the user needs to search:'
        )
        json_text = await _refine_question_gemini(
            f'{prompt} {query}',
            as_json=True,
        )
        data = json.loads(json_text)
        return data
    except Exception as e:
        print('Failed to refine query, using original topic.')
        print(e)
        return {'sentences': [query], 'keywords': [query]}


async def rerank_documents(
    query: str,
    documents: Sequence[str],
    top_n: Optional[int] = None,
) -> List[float]:
    _ensure_initialized()
    client = _STATE.google_rank_client
    config_path = _STATE.google_ranking_config_path
    if client is None or config_path is None:
        raise RuntimeError('Google rerank client not initialized.')
    records = [
        discoveryengine.RankingRecord(id=str(idx), content=str(doc))
        for idx, doc in enumerate(documents)
    ]
    request_kwargs = {
        'ranking_config': config_path,
        'query': query,
        'records': records,
    }
    if top_n:
        request_kwargs['top_n'] = min(int(top_n), len(records))
    model_override = os.getenv(
        'GOOGLE_RERANK_MODEL',
        'semantic-ranker-default@latest',
    ).strip()
    if model_override.lower() != 'none' and model_override:
        request_kwargs['model'] = model_override
    request = discoveryengine.RankRequest(**request_kwargs)
    response = client.rank(request=request)
    scores = [0.0] * len(documents)
    for record in getattr(response, 'records', []):
        try:
            idx = int(record.id)
        except (TypeError, ValueError):
            continue
        if 0 <= idx < len(scores):
            relevance = getattr(record, 'relevance', None)
            if relevance is None:
                relevance = getattr(record, 'score', None)
            if relevance is None:
                relevance = getattr(record, 'relevance_score', None)
            scores[idx] = float(relevance) if relevance is not None else 0.0
    return scores


async def rerank(query: str, documents: Sequence[str]) -> List[float]:
    try:
        return await rerank_documents(query, documents)
    except Exception as exc:
        print('Error:', exc)
        return [0.0] * len(documents)


def truncate_normalization(vector: list) -> list:
    vector = vector[:256]
    norm = math.sqrt(sum(x * x for x in vector))
    if norm > 0:
        inv = 1.0 / norm
        vector = [x * inv for x in vector]
    return vector


def count_tokens(input_str: Union[str, bytes]) -> int:
    if not input_str:
        return 0
    if isinstance(input_str, bytes):
        input_str = input_str.decode('utf-8', errors='ignore')
    input_str = str(input_str)

    weight_ascii = 0.5
    weight_cjk = 1.3
    safe_ratio = 1.1

    count = 0.0
    for char in input_str:
        if ord(char) < 128:
            count += weight_ascii
        else:
            count += weight_cjk

    return math.ceil(count * safe_ratio)


def trim_tokens(
    text: str,
    limit: int = TEI_TOKEN_LIMIT,
    trim_beginning: bool = False,
) -> str:
    text = str(text).strip()
    if not text:
        return ''
    ellipsis = '...'
    trimmed = False

    if count_tokens(text) <= limit:
        return text

    while True:
        prefix = ellipsis if (trimmed and trim_beginning) else ''
        suffix = ellipsis if (trimmed and not trim_beginning) else ''
        current_check = prefix + text + suffix
        token_count = count_tokens(current_check)

        if token_count <= limit:
            break

        trimmed = True
        excess = token_count - limit
        remove_count = max(1, int(excess))
        if trim_beginning:
            text = text[remove_count:]
        else:
            text = text[:-remove_count]

        if not text:
            break

    if trimmed:
        if trim_beginning:
            return ellipsis + text
        return text + ellipsis
    return text


async def text_encode(
    input: Union[str, list],
    query: bool = False,
) -> Union[list, None]:
    if not TEI_API:
        raise EnvironmentError(
            'TEI_API must be configured; local embedding models are no longer '
            'supported.'
        )

    print('> Using TEI API for text encoding...')
    multi_input = not isinstance(input, str)
    values = input if multi_input else [input]

    processed_inputs = []
    for value in values:
        text = str(value)
        if query:
            text = QUERY_PREFIX + text
        processed_inputs.append(trim_tokens(text, limit=TEI_TOKEN_LIMIT))

    async with httpx.AsyncClient() as client:
        response = await client.post(
            f'{TEI_API}/embed',
            json={'inputs': processed_inputs},
            headers={'Content-Type': 'application/json'},
        )

    if response.status_code != 200:
        print('Error:', response.status_code, response.text)
        return [] if multi_input else None

    result = response.json()
    for index in range(len(result)):
        result[index] = truncate_normalization(result[index])
    return result if multi_input else result[0]


def get_pdf_data_urls(
    file_input: Union[str, bytes],
    max_pages: int = 30,
    max_bytes: int = 5 * 1024 * 1024,
) -> List[str]:
    file_content = read_file_bytes(file_input)
    pdf_chunks = split_pdf(
        file_content,
        max_pages=max_pages,
        max_bytes=max_bytes,
    )
    return [
        to_data_url(chunk, mime_type='application/pdf')
        for chunk in pdf_chunks
    ]


async def ocr(
    file_input: Union[str, bytes],
    text_only: bool = False,
) -> Union[dict, str]:
    api_url = os.getenv('AZURE_OCR_ENDPOINT')
    api_key = os.getenv('AZURE_API_KEY')
    if not api_url or not api_key:
        raise EnvironmentError(
            'AZURE_OCR_ENDPOINT or AZURE_API_KEY environment variable is '
            'not set.'
        )
    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {api_key}',
    }
    data_urls = get_pdf_data_urls(file_input)

    async def process_chunk(client, url):
        payload = {
            'model': 'mistral-document-ai-2512',
            'document': {
                'type': 'document_url',
                'document_url': url,
            },
            'include_image_base64': not text_only,
        }
        response = await client.post(
            api_url,
            headers=headers,
            json=payload,
            timeout=60.0,
        )
        if response.status_code != 200:
            print(f'OCR error: {response.text}')
            response.raise_for_status()
        return response.json()

    try:
        results = []
        async with httpx.AsyncClient() as client:
            for url in data_urls:
                results.append(await process_chunk(client, url))
    except Exception as e:
        print(f'OCR failed: {e}')
        raise e

    if text_only:
        markdowns = []
        for res in results:
            for page in res.get('pages', []):
                markdowns.append(page.get('markdown', ''))
        return '\n\n'.join(markdowns)

    if not results:
        raise ValueError('OCR failed: No results')
    merged_resp = results[0]
    for i in range(1, len(results)):
        res = results[i]
        merged_resp.setdefault('pages', []).extend(res.get('pages', []))
    return merged_resp


async def check_markdown_cache(document_id: str) -> Optional[str]:
    bucket_name = os.getenv('GOOGLE_CLOUD_STORAGE_BUCKET')
    if not bucket_name:
        raise EnvironmentError(
            'GOOGLE_CLOUD_STORAGE_BUCKET environment variable is not set.'
        )

    doc_hash = hashlib.sha256(document_id.encode('utf-8')).hexdigest()
    blob_path, public_url = get_public_blob_path_and_url(
        bucket_name,
        doc_hash,
        'md',
        prefix='public/document_cache',
    )

    if await blob_exists_async(bucket_name, blob_path):
        return public_url
    return None


async def ocr_and_pack(
    file_input: Union[str, bytes],
    document_id: Optional[str] = None,
):
    ocr_data = await ocr(file_input, text_only=False)

    bucket_name = os.getenv('GOOGLE_CLOUD_STORAGE_BUCKET')
    if not bucket_name:
        raise EnvironmentError(
            'GOOGLE_CLOUD_STORAGE_BUCKET environment variable is not set.'
        )

    merged_markdown = []

    pages = ocr_data.get('pages', [])
    for page in pages:
        page_markdown = page.get('markdown', '')
        images = page.get('images', [])

        for img in images:
            img_id = img.get('id')
            img_b64 = img.get('image_base64')

            if not img_id or not img_b64:
                continue

            if ',' in img_b64:
                header, encoded = img_b64.split(',', 1)
            else:
                header, encoded = '', img_b64

            ext = 'png'
            if 'image/jpeg' in header:
                ext = 'jpg'
            elif 'image/png' in header:
                ext = 'png'
            elif 'image/webp' in header:
                ext = 'webp'
            elif '.' in img_id:
                ext = img_id.split('.')[-1]

            file_data = base64.b64decode(encoded)
            sha256_hash = hashlib.sha256(file_data).hexdigest()

            blob_path, public_url = get_public_blob_path_and_url(
                bucket_name,
                sha256_hash,
                ext,
                prefix='public/image_cache',
            )

            await upload_bytes_async(
                bucket_name,
                blob_path,
                file_data,
                content_type=f'image/{ext}',
            )
            page_markdown = page_markdown.replace(img_id, public_url)

        merged_markdown.append(page_markdown)

    final_markdown = '\n\n'.join(merged_markdown)

    if document_id:
        doc_hash = hashlib.sha256(document_id.encode('utf-8')).hexdigest()

        pdf_path, _ = get_public_blob_path_and_url(
            bucket_name,
            doc_hash,
            'pdf',
            prefix='public/document_cache',
        )
        if isinstance(file_input, str):
            await upload_file_async(
                bucket_name,
                pdf_path,
                file_input,
                content_type='application/pdf',
            )
        else:
            await upload_bytes_async(
                bucket_name,
                pdf_path,
                file_input,
                content_type='application/pdf',
            )

        md_path, md_url = get_public_blob_path_and_url(
            bucket_name,
            doc_hash,
            'md',
            prefix='public/document_cache',
        )
        await upload_bytes_async(
            bucket_name,
            md_path,
            final_markdown.encode('utf-8'),
            content_type='text/markdown',
        )

        return final_markdown, md_url

    return final_markdown, None


if __name__ == '__main__':
    from lib.env import load_root_env

    load_root_env()
    test_pdf_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), '../tests/test.pdf')
    )
    res = asyncio.run(ocr_and_pack(test_pdf_path))
    print(res)


__all__ = [
    'ChatResponseState',
    'DEFAULT_EMBEDDING_MODEL',
    'DEBUG',
    'GEMINI_MAX_RETRY_ATTEMPTS',
    'MODEL_GEMINI',
    'TEI_API',
    'TEI_TOKEN_LIMIT',
    '_build_tool_list',
    'count_tokens',
    'build_contents',
    'generate',
    'get_client',
    'get_pdf_data_urls',
    'log_usage',
    'refine_query',
    'register_tool',
    'rerank',
    'rerank_documents',
    'stream_chat_response',
    'text_encode',
    'trim_tokens',
    'tool_test',
    'tools',
    'truncate_normalization',
    'ocr',
    'ocr_and_pack',
    'check_markdown_cache',
]
