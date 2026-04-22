import asyncio
import inspect
import json
import logging
import math
import os
import random
import threading
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, List, Mapping, Optional, Sequence, Union

import httpx
import openai
from google.cloud import discoveryengine_v1 as discoveryengine
from openai import AsyncAzureOpenAI
from pydantic import Field, create_model

from lib.azure_openai import (
    AZURE_OPENAI_DEPLOYMENT,
    AZURE_OPENAI_REFINE_DEPLOYMENT,
    AZURE_OPENAI_WEB_SEARCH_DEPLOYMENT,
    get_azure_client,
    resolve_azure_api_key,
)
from lib.upstream import UpstreamGateSpec, run_upstream_operation
from lib.utilitas import read_file_bytes, split_pdf, to_data_url

REFINE_QUERY_MODEL = AZURE_OPENAI_REFINE_DEPLOYMENT
MODEL_LLM = os.environ.get(
    'AZURE_OPENAI_DEPLOYMENT',
    AZURE_OPENAI_DEPLOYMENT,
)
KEY_WORDS_COUNT = 3
MAX_IMAGE_SIZE = (384, 384)
TEI_API = os.getenv('TEI_API', 'http://127.0.0.1:8084')
TEI_TOKEN_LIMIT = 8192
TEI_CONNECT_TIMEOUT_SECONDS = max(
    1.0,
    float(os.getenv('TEI_CONNECT_TIMEOUT_SECONDS', '5')),
)
TEI_READ_TIMEOUT_SECONDS = max(
    1.0,
    float(os.getenv('TEI_READ_TIMEOUT_SECONDS', '60')),
)
TEI_WRITE_TIMEOUT_SECONDS = max(
    1.0,
    float(os.getenv('TEI_WRITE_TIMEOUT_SECONDS', '30')),
)
TEI_POOL_TIMEOUT_SECONDS = max(
    1.0,
    float(os.getenv('TEI_POOL_TIMEOUT_SECONDS', '30')),
)
TEI_MAX_RETRY_ATTEMPTS = max(
    1,
    int(os.getenv('TEI_MAX_RETRY_ATTEMPTS', '2')),
)
QUERY_PREFIX = 'query: '
DEFAULT_EMBEDDING_MODEL = 'Snowflake/snowflake-arctic-embed-m-v2.0'
DEBUG = os.environ.get('DEBUG', 'false').lower() == 'true'
MODEL_MAX_INPUT_TOKENS = 1048576 * 0.7
MODEL_MAX_OUTPUT_TOKENS = 65535
MODEL_MAX_RETRY_ATTEMPTS = max(
    1,
    int(
        os.getenv(
            'AZURE_OPENAI_MAX_RETRY_ATTEMPTS',
            '4',
        )
    ),
)
MODEL_RETRY_BASE_SECONDS = max(
    0.0,
    float(
        os.getenv(
            'AZURE_OPENAI_RETRY_BASE_SECONDS',
            '1.0',
        )
    ),
)
MODEL_RETRY_MAX_SECONDS = max(
    0.0,
    float(
        os.getenv(
            'AZURE_OPENAI_RETRY_MAX_SECONDS',
            '8.0',
        )
    ),
)

_state_lock = threading.Lock()
tools: list[Callable[..., Any]] = []
_default_client: Optional[AsyncAzureOpenAI] = None

DEFAULT_SAMPLING = {
    'temperature': 0.3,
    'top_p': 0.95,
    'max_completion_tokens': MODEL_MAX_OUTPUT_TOKENS,
}
MAX_TOOL_RESULT_ITEMS = max(
    1,
    int(os.getenv('LLM_TOOL_RESULT_ITEMS', '5')),
)
MAX_TOOL_RESULT_TEXT_CHARS = max(
    256,
    int(os.getenv('LLM_TOOL_RESULT_TEXT_CHARS', '1200')),
)
MAX_WEB_SEARCH_RESULT_CHARS = max(
    512,
    int(os.getenv('LLM_WEB_SEARCH_RESULT_CHARS', '5000')),
)
SEARCH_TOOL_NAMES = {
    'query_arxiv_tool',
    'query_pubmed_tool',
    'query_policy_ca_tool',
}
SEARCH_RESULT_PRIORITY_KEYS = (
    'id',
    'title',
    'abstract',
    'pub_date',
    'journal',
    'categories',
    'authors',
    'url_source',
    'url_ii',
)
SEARCH_RESULT_DROP_KEYS = {
    'introduction',
    'content',
    'markdown',
    'chunk_content',
    'text_content',
}


@dataclass
class ChatResponseState:
    response_text: str = ''
    usage_metadata: Any = None
    total_token_count: int = 0


ChatMessage = dict[str, Any]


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
    return resolve_azure_api_key(explicit_token)


def get_client(llm_api_key: Optional[str] = None) -> AsyncAzureOpenAI:
    global _default_client

    normalized_token = llm_api_key.strip() if llm_api_key else None
    if normalized_token:
        return get_azure_client(normalized_token)

    if _default_client is None:
        _default_client = get_azure_client(_resolve_api_key(None))

    return _default_client


def _extract_error_code(exc: Exception) -> Optional[int]:
    for attr in ('status_code', 'code'):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(exc, 'response', None)
    status_code = getattr(response, 'status_code', None)
    if isinstance(status_code, int):
        return status_code
    return None


def _is_retryable_model_error(exc: Exception) -> bool:
    code = _extract_error_code(exc)
    text = str(exc).upper()

    if isinstance(exc, openai.RateLimitError):
        return True

    if isinstance(exc, openai.APIStatusError):
        return code in {429, 500, 502, 503, 504}

    if isinstance(exc, (openai.APIConnectionError, openai.APITimeoutError)):
        return True

    if code in {429, 500, 502, 503, 504}:
        return True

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
    base_delay = MODEL_RETRY_BASE_SECONDS * (2 ** max(0, attempt - 1))
    capped_delay = min(MODEL_RETRY_MAX_SECONDS, base_delay)
    jitter = random.uniform(0.0, capped_delay * 0.2) if capped_delay else 0.0
    return capped_delay + jitter


async def _sleep_before_retry(label: str, attempt: int, exc: Exception) -> None:
    delay = _retry_delay_seconds(attempt)
    next_attempt = attempt + 1
    print(
        f'[Azure OpenAI retry] {label} attempt={next_attempt}/'
        f'{MODEL_MAX_RETRY_ATTEMPTS} delay={delay:.2f}s reason={exc}',
        flush=True,
    )
    await asyncio.sleep(delay)


async def _call_with_model_retries(
    label: str,
    operation: Callable[[], Any],
) -> Any:
    last_exc: Optional[Exception] = None
    for attempt in range(1, MODEL_MAX_RETRY_ATTEMPTS + 1):
        try:
            result = operation()
            if inspect.isawaitable(result):
                return await result
            return result
        except Exception as exc:
            last_exc = exc
            if (
                attempt >= MODEL_MAX_RETRY_ATTEMPTS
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
    model: str = MODEL_LLM,
    llm_api_key: Optional[str] = None,
) -> str:
    client = get_client(llm_api_key)
    request_kwargs: dict[str, Any] = {
        'model': model,
        'messages': [{'role': 'user', 'content': prompt}],
        **DEFAULT_SAMPLING,
    }
    if json:
        request_kwargs['response_format'] = {'type': 'json_object'}
    response = await _call_with_model_retries(
        'generate',
        lambda: client.chat.completions.create(**request_kwargs),
    )
    usage_metadata = getattr(response, 'usage', None)
    log_usage('generate', usage_metadata)
    choices = getattr(response, 'choices', None) or []
    if not choices:
        return ''
    message = getattr(choices[0], 'message', None)
    return _message_text(getattr(message, 'content', None))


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


# def tool_test(str_arg: str) -> str:
#     return f'Success! The input is: {str_arg}.'


def estimate_tokens(text: str) -> int:
    return len(text) // 4


def build_contents(history: list[Any], message: str) -> list[ChatMessage]:
    current_message_tokens = estimate_tokens(message)
    max_context_tokens = max(
        0, MODEL_MAX_INPUT_TOKENS - current_message_tokens
    )
    contents: list[ChatMessage] = []
    used_tokens = 0

    for record in reversed(history):
        user_tokens = estimate_tokens(record.user_message)
        assistant_tokens = estimate_tokens(record.agent_message)
        turn_tokens = user_tokens + assistant_tokens
        if used_tokens + turn_tokens > max_context_tokens:
            break
        contents.insert(0, {'role': 'assistant', 'content': record.agent_message})
        contents.insert(0, {'role': 'user', 'content': record.user_message})
        used_tokens += turn_tokens

    contents.append({'role': 'user', 'content': message})
    return contents


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
                continue
            if isinstance(item, dict):
                if item.get('type') == 'text' and item.get('text'):
                    parts.append(str(item['text']))
                    continue
                text_value = item.get('text')
                if isinstance(text_value, str):
                    parts.append(text_value)
                    continue
            text_value = getattr(item, 'text', None)
            if isinstance(text_value, str):
                parts.append(text_value)
        return ''.join(parts)
    text_value = getattr(content, 'text', None)
    if isinstance(text_value, str):
        return text_value
    return ''


def _usage_fields(
    usage: Any,
) -> tuple[Optional[int], Optional[int], Optional[int]]:
    if usage is None:
        return None, None, None
    prompt_tokens = getattr(usage, 'prompt_tokens', None)
    completion_tokens = getattr(usage, 'completion_tokens', None)
    total_tokens = getattr(usage, 'total_tokens', None)
    if total_tokens is None:
        total_tokens = getattr(usage, 'total_token_count', None)
    if prompt_tokens is None:
        prompt_tokens = getattr(usage, 'prompt_token_count', None)
    if completion_tokens is None:
        completion_tokens = getattr(usage, 'candidates_token_count', None)
    return prompt_tokens, completion_tokens, total_tokens


def _convert_contents_to_messages(
    contents: list[ChatMessage],
    system_instruction: Optional[str] = None,
) -> list[ChatMessage]:
    messages: list[dict[str, Any]] = []
    if system_instruction:
        messages.append({'role': 'system', 'content': system_instruction})

    for content in contents:
        role = str(content.get('role') or 'user').strip() or 'user'
        text = _message_text(content.get('content')).strip()
        if not text:
            continue
        messages.append({'role': role, 'content': text})

    return messages


async def _run_grounded_search(
    query: str,
    llm_api_key: Optional[str] = None,
) -> str:
    client = get_client(llm_api_key)
    response = await _call_with_model_retries(
        'web_search',
        lambda: client.responses.create(
            model=AZURE_OPENAI_WEB_SEARCH_DEPLOYMENT,
            tools=[{'type': 'web_search'}],
            tool_choice='auto',
            input=query,
        ),
    )
    log_usage('web_search', getattr(response, 'usage', None))
    return getattr(response, 'output_text', None) or ''


def _build_web_search_tool(
    llm_api_key: Optional[str] = None,
) -> Callable[..., Any]:
    async def web_search(query: str) -> str:
        """Search the web for up-to-date information.

        Args:
          query: The web search query.
        """
        return await _run_grounded_search(query, llm_api_key=llm_api_key)

    return web_search


def _build_tool_list(llm_api_key: Optional[str] = None) -> list[Any]:
    configured_tools: list[Any] = []
    seen_names: set[str] = set()

    for tool in [_build_web_search_tool(llm_api_key), *list(tools)]:
        tool_name = getattr(tool, '__name__', None)
        if tool_name and tool_name in seen_names:
            continue
        if tool_name:
            seen_names.add(tool_name)
        configured_tools.append(tool)

    return configured_tools


def _docstring_sections(func: Callable[..., Any]) -> tuple[str, dict[str, str]]:
    doc = inspect.getdoc(func) or ''
    if not doc:
        return '', {}

    lines = [line.rstrip() for line in doc.splitlines()]
    description_lines: list[str] = []
    param_docs: dict[str, str] = {}
    in_args = False
    current_arg: Optional[str] = None

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            if not in_args and description_lines:
                break
            continue
        if line == 'Args:':
            in_args = True
            continue
        if not in_args:
            description_lines.append(line)
            continue

        if ':' in line:
            name, desc = line.split(':', 1)
            name = name.strip()
            if name:
                current_arg = name
                param_docs[name] = desc.strip()
                continue
        if current_arg:
            param_docs[current_arg] = (
                f'{param_docs[current_arg]} {line}'.strip()
            )

    return ' '.join(description_lines).strip(), param_docs


def _build_tool_param_model(tool: Callable[..., Any]) -> type[Any]:
    signature = inspect.signature(tool)
    description, param_docs = _docstring_sections(tool)
    fields: dict[str, tuple[Any, Any]] = {}

    for param_name, parameter in signature.parameters.items():
        if parameter.kind not in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            continue
        annotation = (
            parameter.annotation
            if parameter.annotation is not inspect.Signature.empty
            else Any
        )
        default = (
            parameter.default
            if parameter.default is not inspect.Signature.empty
            else ...
        )
        if param_docs.get(param_name):
            fields[param_name] = (
                annotation,
                Field(default=default, description=param_docs[param_name]),
            )
        else:
            fields[param_name] = (annotation, default)

    model_name = ''.join(
        part.capitalize()
        for part in tool.__name__.split('_')
    ) or 'ToolParams'
    model = create_model(model_name, **fields)
    if description:
        model.__doc__ = description
    return model


def _build_openai_tool_specs(
    llm_api_key: Optional[str] = None,
) -> tuple[list[Any], dict[str, Callable[..., Any]]]:
    tool_specs: list[Any] = []
    tool_map: dict[str, Callable[..., Any]] = {}

    for tool in _build_tool_list(llm_api_key):
        tool_name = getattr(tool, '__name__', None)
        if not tool_name:
            continue
        tool_map[tool_name] = tool
        description, _ = _docstring_sections(tool)
        param_model = _build_tool_param_model(tool)
        tool_specs.append(
            openai.pydantic_function_tool(
                param_model,
                name=tool_name,
                description=description or None,
            )
        )

    return tool_specs, tool_map


def _truncate_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return f'{value[:limit].rstrip()}\n...[truncated]'


def _compact_search_result_entry(result: Mapping[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key in SEARCH_RESULT_PRIORITY_KEYS:
        if key not in result:
            continue
        value = result[key]
        if key == 'abstract' and isinstance(value, str):
            compact[key] = _truncate_text(
                value,
                MAX_TOOL_RESULT_TEXT_CHARS,
            )
        elif key == 'authors' and isinstance(value, list):
            compact[key] = value[:8]
        elif key == 'categories' and isinstance(value, list):
            compact[key] = value[:8]
        else:
            compact[key] = value

    for key in result:
        if key in compact or key in SEARCH_RESULT_DROP_KEYS:
            continue
        value = result[key]
        if isinstance(value, str):
            compact[key] = _truncate_text(
                value,
                min(256, MAX_TOOL_RESULT_TEXT_CHARS),
            )
        elif isinstance(value, list):
            compact[key] = value[:8]
        else:
            compact[key] = value
    return compact


def _compact_tool_result(result: Any, tool_name: str) -> Any:
    if result is None:
        return ''
    if tool_name == 'web_search' and isinstance(result, str):
        return _truncate_text(result, MAX_WEB_SEARCH_RESULT_CHARS)
    if tool_name in SEARCH_TOOL_NAMES and isinstance(result, list):
        compact_results: list[Any] = []
        for item in result[:MAX_TOOL_RESULT_ITEMS]:
            if isinstance(item, Mapping):
                compact_results.append(_compact_search_result_entry(item))
            else:
                compact_results.append(item)
        return compact_results
    return result


def _serialize_tool_result(result: Any, tool_name: str = '') -> str:
    if result is None:
        return ''
    compact_result = _compact_tool_result(result, tool_name)
    if isinstance(compact_result, str):
        return compact_result
    return json.dumps(
        compact_result,
        ensure_ascii=False,
        default=str,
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


async def _invoke_tool_function(
    function: Callable[..., Any],
    function_args: dict[str, Any],
) -> Any:
    if inspect.iscoroutinefunction(function):
        return await function(**function_args)
    return await asyncio.to_thread(function, **function_args)


async def _execute_tool_call(
    function_name: str,
    function: Optional[Callable[..., Any]],
    function_args: dict[str, Any],
) -> Any:
    started = time.perf_counter()
    if function is None:
        return f'Error: Tool {function_name} not found.'
    try:
        result = await _invoke_tool_function(function, function_args)
        elapsed = time.perf_counter() - started
        print(
            f'[Agent tool] {function_name} completed in {elapsed:.3f}s',
        )
        return result
    except Exception as exc:
        elapsed = time.perf_counter() - started
        print(
            f'[Agent tool] {function_name} failed in {elapsed:.3f}s: {exc}',
        )
        print(f'Tool execution error: {exc}')
        return f'Error executing tool {function_name}: {exc}'


def log_usage(
    label: str,
    usage_metadata: Any,
    session_id: Optional[str] = None,
) -> None:
    if usage_metadata is None:
        return

    prompt_tokens, completion_tokens, total_tokens = _usage_fields(
        usage_metadata
    )
    if total_tokens is None:
        return

    parts = [f'[Azure OpenAI usage] {label}']
    if session_id is not None:
        parts.append(f'session_id={session_id}')
    parts.extend(
        [
            f'prompt_tokens={prompt_tokens}',
            f'response_tokens={completion_tokens}',
            f'total_tokens={total_tokens}',
        ]
    )
    print(*parts)


async def stream_chat_response(
    contents: list[ChatMessage],
    *,
    system_instruction: Optional[str] = None,
    llm_api_key: Optional[str] = None,
    yield_thinking: bool = False,
    yield_tools: bool = False,
    template_expender: Optional[Callable[[str], Any]] = None,
    state: Optional[ChatResponseState] = None,
) -> AsyncIterator[str]:
    conversation = _convert_contents_to_messages(contents, system_instruction)
    client = get_client(llm_api_key)
    tool_specs, tool_map = _build_openai_tool_specs(llm_api_key)

    response_text = ''
    total_token_count = 0
    usage_metadata = None

    iteration = 0
    while True:
        iteration += 1
        iteration_started = time.perf_counter()
        if DEBUG:
            print(
                f'\n[Agent send] Iteration {iteration}, '
                f'contents turns: {len(conversation)}'
            )
            for index, content in enumerate(conversation):
                print(
                    f'  Turn {index}: role={content.get("role")}, '
                    f'has_tool_calls={bool(content.get("tool_calls"))}'
                )

        attempt = 0
        while True:
            attempt += 1
            thinking_open = False
            emitted_output = False
            turn_usage_metadata = None
            line_buffer = ''
            function_calls_this_turn: list[dict[str, Any]] = []
            tool_call_buffers: dict[int, dict[str, Any]] = {}
            turn_response_text = ''

            try:
                stream = await client.chat.completions.create(
                    model=MODEL_LLM,
                    messages=conversation,
                    tools=tool_specs or openai.NOT_GIVEN,
                    tool_choice='auto' if tool_specs else openai.NOT_GIVEN,
                    parallel_tool_calls=(
                        True if tool_specs else openai.NOT_GIVEN
                    ),
                    stream=True,
                    stream_options={'include_usage': True},
                    **DEFAULT_SAMPLING,
                )
                async for chunk in stream:
                    usage = getattr(chunk, 'usage', None)
                    if usage is not None:
                        turn_usage_metadata = usage

                    choices = getattr(chunk, 'choices', None)
                    if not isinstance(choices, list) or not choices:
                        continue

                    for choice in choices:
                        delta = getattr(choice, 'delta', None)
                        if delta is None:
                            continue

                        if thinking_open and not yield_thinking:
                            thinking_open = False

                        delta_text = _message_text(
                            getattr(delta, 'content', None)
                        )
                        if delta_text:
                            if thinking_open:
                                yield '\n</think>\n\n'
                                emitted_output = True
                                thinking_open = False

                            turn_response_text += delta_text
                            line_buffer += delta_text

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

                        tool_calls = getattr(delta, 'tool_calls', None) or []
                        for tool_call in tool_calls:
                            index = getattr(tool_call, 'index', None)
                            if index is None:
                                index = len(tool_call_buffers)
                            entry = tool_call_buffers.setdefault(
                                index,
                                {
                                    'id': None,
                                    'type': 'function',
                                    'function': {
                                        'name': '',
                                        'arguments': '',
                                    },
                                },
                            )
                            tool_call_id = getattr(tool_call, 'id', None)
                            if tool_call_id:
                                entry['id'] = tool_call_id
                            tool_call_type = getattr(tool_call, 'type', None)
                            if tool_call_type:
                                entry['type'] = tool_call_type
                            function = getattr(tool_call, 'function', None)
                            if function is None:
                                continue
                            function_name = getattr(function, 'name', None)
                            if function_name:
                                entry['function']['name'] = function_name
                            function_arguments = getattr(
                                function,
                                'arguments',
                                None,
                            )
                            if function_arguments:
                                entry['function']['arguments'] += (
                                    function_arguments
                                )

                if thinking_open:
                    yield '\n</think>\n\n'
                    emitted_output = True
                if line_buffer:
                    yield await _render_chunk(line_buffer, template_expender)
                    emitted_output = True

                response_text += turn_response_text
                usage_metadata = turn_usage_metadata
                function_calls_this_turn = [
                    value
                    for _, value in sorted(tool_call_buffers.items())
                    if value.get('function', {}).get('name')
                ]
                break
            except Exception as exc:
                can_retry = (
                    attempt < MODEL_MAX_RETRY_ATTEMPTS
                    and _is_retryable_model_error(exc)
                    and not emitted_output
                )
                if can_retry:
                    await _sleep_before_retry('send', attempt, exc)
                    continue
                raise

        if DEBUG:
            elapsed = time.perf_counter() - iteration_started
            print(
                f'[Agent send] Turn {iteration} finished. '
                f'FCs: {len(function_calls_this_turn)} '
                f'elapsed={elapsed:.3f}s'
            )

        if usage_metadata is not None:
            _, _, total_token_count = _usage_fields(usage_metadata)
            if total_token_count is None:
                total_token_count = 0

        if function_calls_this_turn:
            assistant_message: dict[str, Any] = {
                'role': 'assistant',
                'content': turn_response_text,
                'tool_calls': [],
            }
            conversation.append(assistant_message)
            if yield_tools and DEBUG:
                yield '\n<tools>\n'

            tool_invocations: list[tuple[str, str, dict[str, Any]]] = []
            for index, function_call in enumerate(function_calls_this_turn):
                function_name = function_call['function']['name']
                function_args_text = (
                    function_call.get('function', {}).get('arguments')
                    or '{}'
                )
                function_id = function_call.get('id') or (
                    f'call_{iteration}_{index}'
                )
                try:
                    function_args = json.loads(function_args_text)
                    if not isinstance(function_args, dict):
                        function_args = {}
                except json.JSONDecodeError:
                    function_args = {}

                if yield_tools and DEBUG:
                    tools_str = f'ƒ {function_name}'
                    for arg_key, arg_val in function_args.items():
                        tools_str += f'\n- {arg_key}: {arg_val}'
                    yield tools_str + '\n'

                assistant_message['tool_calls'].append(
                    {
                        'id': function_id,
                        'type': 'function',
                        'function': {
                            'name': function_name,
                            'arguments': json.dumps(
                                function_args,
                                ensure_ascii=False,
                            ),
                        },
                    }
                )
                tool_invocations.append(
                    (function_id, function_name, function_args)
                )

            tool_results = await asyncio.gather(
                *[
                    _execute_tool_call(
                        function_name,
                        tool_map.get(function_name),
                        function_args,
                    )
                    for _, function_name, function_args in tool_invocations
                ]
            )

            for (
                function_id,
                _function_name,
                _function_args,
            ), result in zip(tool_invocations, tool_results):
                if yield_tools and DEBUG:
                    yield f'= {result}\n'

                conversation.append(
                    {
                        'role': 'tool',
                        'tool_call_id': function_id,
                        'content': _serialize_tool_result(
                            result,
                            tool_name=_function_name,
                        ),
                    }
                )

            if yield_tools and DEBUG:
                yield '</tools>\n'

            continue

        if turn_response_text:
            conversation.append(
                {
                    'role': 'assistant',
                    'content': turn_response_text,
                }
            )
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


async def _refine_query_with_llm(prompt: str, as_json: bool = False) -> str:
    proxy = os.getenv('AZURE_OPENAI_PROXY')
    if proxy:
        os.environ['ALL_PROXY'] = proxy
    client = get_client()
    request_kwargs: dict[str, Any] = {
        'model': REFINE_QUERY_MODEL,
        'messages': [{'role': 'user', 'content': prompt}],
        'temperature': 0.7,
        'top_p': 0.95,
        'max_completion_tokens': 8192,
    }
    if as_json:
        request_kwargs['response_format'] = {'type': 'json_object'}
    try:
        response = await _call_with_model_retries(
            'refine_query',
            lambda: client.chat.completions.create(**request_kwargs),
        )
    finally:
        if proxy:
            os.environ.pop('ALL_PROXY', None)
    choices = getattr(response, 'choices', None) or []
    if not choices:
        return ''
    message = getattr(choices[0], 'message', None)
    return _message_text(getattr(message, 'content', None))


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
        json_text = await _refine_query_with_llm(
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

    timeout = httpx.Timeout(
        connect=TEI_CONNECT_TIMEOUT_SECONDS,
        read=TEI_READ_TIMEOUT_SECONDS,
        write=TEI_WRITE_TIMEOUT_SECONDS,
        pool=TEI_POOL_TIMEOUT_SECONDS,
    )
    response = None
    for attempt in range(1, TEI_MAX_RETRY_ATTEMPTS + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    f'{TEI_API}/embed',
                    json={'inputs': processed_inputs},
                    headers={'Content-Type': 'application/json'},
                )
            break
        except (
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
        ) as exc:
            if attempt >= TEI_MAX_RETRY_ATTEMPTS:
                raise
            await asyncio.sleep(min(2.0, 0.5 * attempt))
            print(
                f'[TEI retry] attempt={attempt + 1}/{TEI_MAX_RETRY_ATTEMPTS} '
                f'reason={exc}',
                flush=True,
            )

    assert response is not None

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
        response = await run_upstream_operation(
            UpstreamGateSpec(
                'azure_ocr',
                6.0,
            ),
            lambda: client.post(
                api_url,
                headers=headers,
                json=payload,
                timeout=60.0,
            ),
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


__all__ = [
    'ChatResponseState',
    'DEFAULT_EMBEDDING_MODEL',
    'DEBUG',
    'MODEL_MAX_RETRY_ATTEMPTS',
    'MODEL_LLM',
    'TEI_API',
    'TEI_TOKEN_LIMIT',
    '_build_openai_tool_specs',
    '_build_tool_list',
    '_convert_contents_to_messages',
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
    'tools',
    'truncate_normalization',
    'ocr',
]
