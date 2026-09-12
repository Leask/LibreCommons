import asyncio
import inspect
import json
import logging
import os
import random
import time
from collections.abc import AsyncIterator, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, List, Mapping, Optional
from urllib.parse import parse_qs, urlparse

import httpx
import openai
from openai import AsyncAzureOpenAI
from pydantic import Field, create_model

from lib.prompts import build_refine_query_prompt
from lib.retrieval import MAX_AUTHORS_AND_ORGS, normalize_topic_items


logger = logging.getLogger(__name__)

# The API layer sets this at the request boundary, while shared lib code reads
# it when constructing Azure clients. Keeping it here avoids lib -> api imports.
current_llm_api_key: ContextVar[str | None] = ContextVar(
    'current_llm_api_key',
    default=None,
)

_RAW_AZURE_OPENAI_ENDPOINT = (
    os.getenv('AZURE_OPENAI_ENDPOINT')
    or ''
).strip()
DEFAULT_AZURE_OPENAI_API_VERSION = '2025-04-01-preview'
DEFAULT_AZURE_OPENAI_DEPLOYMENT = 'gpt-5.4'
DEFAULT_AZURE_OPENAI_DEPLOYMENT_FAST = 'gpt-5.4-mini'


def _env_or_default(name: str, default: str) -> str:
    value = os.getenv(name)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return default


def _extract_api_version(raw_endpoint: str) -> Optional[str]:
    if not raw_endpoint:
        return None
    parsed = urlparse(raw_endpoint)
    values = parse_qs(parsed.query).get('api-version') or []
    if not values:
        return None
    return values[0].strip() or None


def _normalize_azure_endpoint(raw_endpoint: str) -> str:
    if not raw_endpoint:
        return ''
    parsed = urlparse(raw_endpoint)
    if parsed.scheme and parsed.netloc:
        return f'{parsed.scheme}://{parsed.netloc}/'
    return raw_endpoint


AZURE_OPENAI_API_VERSION = _env_or_default(
    'AZURE_OPENAI_API_VERSION',
    _extract_api_version(_RAW_AZURE_OPENAI_ENDPOINT)
    or DEFAULT_AZURE_OPENAI_API_VERSION,
)
AZURE_OPENAI_ENDPOINT = _normalize_azure_endpoint(_RAW_AZURE_OPENAI_ENDPOINT)
AZURE_OPENAI_DEPLOYMENT = _env_or_default(
    'AZURE_OPENAI_DEPLOYMENT',
    _env_or_default('MODEL_LLM', DEFAULT_AZURE_OPENAI_DEPLOYMENT),
)
AZURE_OPENAI_DEPLOYMENT_FAST = _env_or_default(
    'AZURE_OPENAI_DEPLOYMENT_FAST',
    DEFAULT_AZURE_OPENAI_DEPLOYMENT_FAST,
)
MODEL_LLM = _env_or_default(
    'AZURE_OPENAI_DEPLOYMENT',
    AZURE_OPENAI_DEPLOYMENT,
)
KEY_WORDS_COUNT = 3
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
DEFAULT_SAMPLING = {
    'temperature': 0.3,
    'top_p': 0.95,
    'max_output_tokens': MODEL_MAX_OUTPUT_TOKENS,
}
MAX_TOOL_RESULT_ITEMS = max(
    1,
    int(os.getenv('LLM_TOOL_RESULT_ITEMS', '5')),
)
MAX_TOOL_RESULT_TEXT_CHARS = max(
    256,
    int(os.getenv('LLM_TOOL_RESULT_TEXT_CHARS', '1200')),
)
MAX_TOOL_AUTHOR_ORG_ITEMS = MAX_AUTHORS_AND_ORGS + 1
MAX_PROGRESS_ARG_CHARS = max(
    120,
    int(os.getenv('LLM_PROGRESS_ARG_CHARS', '500')),
)
SEARCH_TOOL_NAMES = {
    'query_arxiv_tool',
    'query_pubmed_tool',
    'query_policy_tool',
}
ARXIV_TOOL_RESULT_KEYS = (
    'id',
    'title',
    'abstract',
    'authors',
    'organizations',
    'categories',
    'publish_date',
    'citation_count',
    'extended',
    'url',
    'url_source',
)
PUBMED_TOOL_RESULT_KEYS = (
    'id',
    'title',
    'abstract',
    'authors',
    'journal',
    'doi',
    'categories',
    'publish_date',
    'citation_count',
    'extended',
    'url',
    'url_source',
)
POLICY_TOOL_RESULT_KEYS = (
    'id',
    'title',
    'abstract',
    'publish_date',
    'journal',
    'extended',
    'url',
)

tools: list[Callable[..., Any]] = []
_default_client: Optional[AsyncAzureOpenAI] = None


@dataclass
class ChatResponseState:
    response_text: str = ''
    usage_metadata: Any = None
    total_token_count: int = 0


@dataclass(frozen=True)
class ChatProgressEvent:
    text: str
    kind: str = 'status'
    payload: dict[str, Any] = field(default_factory=dict)


ChatMessage = dict[str, Any]


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)


def resolve_azure_api_key(explicit_token: Optional[str] = None) -> str:
    if explicit_token:
        return explicit_token

    active_token = current_llm_api_key.get()
    if active_token:
        return active_token

    for env_name in ('AZURE_OPENAI_API_KEY', 'OPENAI_API_KEY'):
        token = os.getenv(env_name)
        if isinstance(token, str) and token.strip():
            return token.strip()

    raise RuntimeError(
        'AZURE_OPENAI_API_KEY environment variable is not set and '
        'no request token was provided.'
    )


def get_client(llm_api_key: Optional[str] = None) -> AsyncAzureOpenAI:
    global _default_client

    endpoint = AZURE_OPENAI_ENDPOINT
    if not endpoint:
        raise RuntimeError(
            'AZURE_OPENAI_ENDPOINT environment variable is not set.'
        )

    normalized_token = llm_api_key.strip() if llm_api_key else None
    if normalized_token:
        return AsyncAzureOpenAI(
            api_version=AZURE_OPENAI_API_VERSION,
            azure_endpoint=endpoint,
            api_key=normalized_token,
            max_retries=0,
        )

    active_token = current_llm_api_key.get()
    if active_token:
        return AsyncAzureOpenAI(
            api_version=AZURE_OPENAI_API_VERSION,
            azure_endpoint=endpoint,
            api_key=active_token,
            max_retries=0,
        )

    if _default_client is None:
        _default_client = AsyncAzureOpenAI(
            api_version=AZURE_OPENAI_API_VERSION,
            azure_endpoint=endpoint,
            api_key=resolve_azure_api_key(None),
            max_retries=0,
        )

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
        'input': prompt,
        **DEFAULT_SAMPLING,
    }
    if json:
        request_kwargs['text'] = {'format': {'type': 'json_object'}}
    response = await _call_with_model_retries(
        'generate',
        lambda: client.responses.create(**request_kwargs),
    )
    usage_metadata = getattr(response, 'usage', None)
    log_usage('generate', usage_metadata)
    return getattr(response, 'output_text', None) or ''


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
        contents.insert(
            0, {'role': 'assistant', 'content': record.agent_message})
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


def _convert_contents_to_input_items(
    contents: list[ChatMessage],
) -> list[ChatMessage]:
    messages: list[dict[str, Any]] = []
    for content in contents:
        role = str(content.get('role') or 'user').strip() or 'user'
        if role not in {'user', 'assistant', 'system', 'developer'}:
            continue
        text = _message_text(content.get('content')).strip()
        if not text:
            continue
        message: dict[str, Any] = {
            'type': 'message',
            'role': role,
            'content': text,
        }
        if role == 'assistant':
            message['phase'] = 'final_answer'
        messages.append(message)
    return messages


def _build_tool_list() -> list[Any]:
    configured_tools: list[Any] = []
    seen_names: set[str] = set()

    for tool in list(tools):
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


def _build_responses_tool_specs() -> tuple[list[Any], dict[str, Callable[..., Any]]]:
    tool_specs: list[Any] = []
    tool_map: dict[str, Callable[..., Any]] = {}

    tool_specs.append({'type': 'web_search'})

    for tool in _build_tool_list():
        tool_name = getattr(tool, '__name__', None)
        if not tool_name:
            continue
        tool_map[tool_name] = tool
        description, _ = _docstring_sections(tool)
        param_model = _build_tool_param_model(tool)
        schema = param_model.model_json_schema()
        tool_specs.append(
            {
                'type': 'function',
                'name': tool_name,
                'description': description or '',
                'parameters': schema,
            }
        )

    return tool_specs, tool_map


def _truncate_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return f'{value[:limit].rstrip()}\n...[truncated]'


def _compact_list_field(key: str, value: list[Any]) -> list[Any]:
    if key in {'authors', 'organizations'}:
        return value[:MAX_TOOL_AUTHOR_ORG_ITEMS]
    if key == 'categories':
        return value[:8]
    return value


def _compact_field_value(key: str, value: Any) -> Any:
    if isinstance(value, str) and key == 'abstract':
        return _truncate_text(value, MAX_TOOL_RESULT_TEXT_CHARS)
    if isinstance(value, list):
        return _compact_list_field(key, value)
    return value


def _compact_extended_field(value: Any, tool_name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    if tool_name == 'query_policy_tool':
        keep_keys = {
            'issuing_body',
            'jurisdiction_code',
            'jurisdiction_name',
            'corpus_code',
            'language',
            'instrument',
            'bindingness',
            'binding_scope',
            'doc_status',
            'effective_from',
            'effective_to',
            'as_of_date',
        }
    elif tool_name == 'query_pubmed_tool':
        keep_keys = {
            'citation_score',
            'impact_score',
            'pmid',
        }
    else:
        keep_keys = set()
    compact = {
        key: value.get(key)
        for key in keep_keys
        if _has_template_value(value.get(key))
    }
    return compact


def _has_template_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    if isinstance(value, (int, float)) and value == 0:
        return False
    return True


def _compact_search_result_entry(
    result: Mapping[str, Any],
    tool_name: str,
) -> dict[str, Any]:
    if tool_name == 'query_pubmed_tool':
        template_keys = PUBMED_TOOL_RESULT_KEYS
    elif tool_name == 'query_policy_tool':
        template_keys = POLICY_TOOL_RESULT_KEYS
    else:
        template_keys = ARXIV_TOOL_RESULT_KEYS

    compact: dict[str, Any] = {}
    for key in template_keys:
        if key not in result:
            continue
        value = result[key]
        if key == 'extended':
            value = _compact_extended_field(value, tool_name)
        else:
            value = _compact_field_value(key, value)
        if not _has_template_value(value):
            continue
        compact[key] = value
    return compact


def _compact_tool_result(result: Any, tool_name: str) -> Any:
    if result is None:
        return ''
    if tool_name in SEARCH_TOOL_NAMES and isinstance(result, list):
        compact_results: list[Any] = []
        for item in result[:MAX_TOOL_RESULT_ITEMS]:
            if isinstance(item, Mapping):
                compact_results.append(
                    _compact_search_result_entry(item, tool_name)
                )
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


def _describe_tool_progress(
    function_name: str,
    function_args: Mapping[str, Any],
    *,
    completed: bool = False,
    include_args: bool = False,
) -> str:
    verb = 'Finished' if completed else 'Running'
    suffix = ''
    if include_args and function_args:
        args_text = json.dumps(
            function_args,
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        if len(args_text) > MAX_PROGRESS_ARG_CHARS:
            args_text = f'{args_text[:MAX_PROGRESS_ARG_CHARS].rstrip()}...'
        suffix = f' args={args_text}'
    if function_name == 'query_arxiv_tool':
        return f'{verb} arXiv search via {function_name}.{suffix}'
    if function_name == 'query_pubmed_tool':
        return f'{verb} PubMed search via {function_name}.{suffix}'
    if function_name == 'query_policy_tool':
        return f'{verb} policy search via {function_name}.{suffix}'
    if function_name == 'query_chunks_in_document':
        document_id = function_args.get('document_id') or function_args.get('id')
        if isinstance(document_id, str) and document_id.strip():
            return (
                f'{verb} in-document search via {function_name} '
                f'for {document_id.strip()}.{suffix}'
            )
        return f'{verb} in-document search via {function_name}.{suffix}'
    if function_name == 'get_meta_by_id':
        return f'{verb} document metadata lookup via {function_name}.{suffix}'
    if function_name in {
        'fetch_markdown_by_id_for_view',
        'fetch_markdown_by_id_for_analysis',
    }:
        return f'{verb} document markdown retrieval via {function_name}.{suffix}'
    if function_name == 'get_current_time':
        return f'{verb} current-time lookup via {function_name}.{suffix}'
    if function_name == 'get_knowledge_cutoff_date':
        return f'{verb} knowledge-cutoff lookup via {function_name}.{suffix}'
    return f'{verb} {function_name}.{suffix}'


def _describe_reasoning_progress(*, completed: bool = False) -> str:
    if completed:
        return 'Finished reasoning.'
    return 'Reasoning about the request.'


def _reasoning_progress_event(
    text: str,
    *,
    status: str,
) -> ChatProgressEvent:
    return ChatProgressEvent(
        text=text,
        kind='reasoning',
        payload={'status': status},
    )


def _tool_output_summary(result: Any, tool_name: str) -> str:
    serialized = _serialize_tool_result(result, tool_name=tool_name)
    if len(serialized) <= MAX_PROGRESS_ARG_CHARS:
        return serialized
    return f'{serialized[:MAX_PROGRESS_ARG_CHARS].rstrip()}...'


def _tool_progress_event(
    *,
    function_id: str,
    function_name: str,
    function_args: Mapping[str, Any],
    completed: bool = False,
    result: Any = None,
) -> ChatProgressEvent:
    payload: dict[str, Any] = {
        'tool': function_name,
        'status': 'completed' if completed else 'running',
        'call_id': function_id,
        'input': dict(function_args),
    }
    if completed:
        payload['output_summary'] = _tool_output_summary(
            result,
            tool_name=function_name,
        )
    return ChatProgressEvent(
        text=_describe_tool_progress(
            function_name,
            function_args,
            completed=completed,
            include_args=True,
        ),
        kind='tool_result' if completed else 'tool_call',
        payload=payload,
    )


async def _execute_tool_call_with_index(
    index: int,
    function_name: str,
    function: Optional[Callable[..., Any]],
    function_args: dict[str, Any],
) -> tuple[int, Any]:
    result = await _execute_tool_call(
        function_name,
        function,
        function_args,
    )
    return index, result


def _extract_response_function_calls(response: Any) -> list[Any]:
    output_items = getattr(response, 'output', None) or []
    return [
        item
        for item in output_items
        if _function_call_value(item, 'type') == 'function_call'
    ]


def _function_call_value(
    function_call: Any,
    key: str,
    default: Any = None,
) -> Any:
    if isinstance(function_call, Mapping):
        return function_call.get(key, default)
    return getattr(function_call, key, default)


def _function_call_input_item(
    function_call: Any,
    *,
    call_id: str,
    name: str,
    arguments: str,
) -> dict[str, Any]:
    item: dict[str, Any] = {'type': 'function_call'}
    for key in ('id', 'call_id', 'name', 'arguments', 'status'):
        value = _function_call_value(function_call, key)
        if value is not None:
            item[key] = value
    item.setdefault('call_id', call_id)
    item.setdefault('name', name)
    item.setdefault('arguments', arguments)
    return item


def _describe_response_terminal_issue(
    event_type: str,
    response: Any = None,
    error_event: Any = None,
) -> str:
    parts = [f'Responses stream ended with {event_type}.']

    status = getattr(response, 'status', None)
    if status:
        parts.append(f'status={status}')

    response_error = getattr(response, 'error', None)
    error_code = getattr(response_error, 'code', None)
    error_message = getattr(response_error, 'message', None)
    if error_code or error_message:
        parts.append(f'error={error_code or "unknown"}:{error_message or ""}')

    incomplete_details = getattr(response, 'incomplete_details', None)
    if incomplete_details:
        parts.append(f'incomplete={incomplete_details}')

    event_code = getattr(error_event, 'code', None)
    event_message = getattr(error_event, 'message', None)
    if event_code or event_message:
        parts.append(
            f'event_error={event_code or "unknown"}:{event_message or ""}'
        )

    return ' '.join(parts)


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
    yield_thinking: bool = True,
    yield_tools: bool = False,
    yield_progress_events: bool = False,
    template_expender: Optional[Callable[[str], Any]] = None,
    state: Optional[ChatResponseState] = None,
) -> AsyncIterator[str | ChatProgressEvent]:
    pending_input = list(_convert_contents_to_input_items(contents))
    client = get_client(llm_api_key)
    tool_specs, tool_map = _build_responses_tool_specs()

    response_text = ''
    total_token_count = 0
    usage_metadata = None

    iteration = 0
    while True:
        iteration += 1
        iteration_started = time.perf_counter()
        if DEBUG:
            print(f'\n[Agent send] Iteration {iteration}')

        attempt = 0
        while True:
            attempt += 1
            emitted_output = False
            line_buffer = ''
            function_calls_this_turn: list[Any] = []
            turn_response_text = ''
            terminal_response = None
            terminal_event_type: Optional[str] = None
            response_error_event = None

            try:
                reasoning_active = False
                reasoning_buffer = ''
                if yield_thinking and yield_progress_events:
                    reasoning_active = True
                    yield _reasoning_progress_event(
                        _describe_reasoning_progress(),
                        status='running',
                    )

                request_kwargs: dict[str, Any] = {
                    'model': MODEL_LLM,
                    'input': list(pending_input),
                    'tools': tool_specs or openai.NOT_GIVEN,
                    'tool_choice': 'auto',
                    'parallel_tool_calls': True,
                    'stream': True,
                    # Keep each streamed tool turn self-contained. Azure
                    # Responses can reject previous_response_id on some
                    # deployments, which should not make A2A tool calls flaky.
                    'previous_response_id': openai.NOT_GIVEN,
                    **DEFAULT_SAMPLING,
                }
                if system_instruction:
                    request_kwargs['instructions'] = system_instruction

                stream = await client.responses.create(**request_kwargs)
                async for event in stream:
                    event_type = getattr(event, 'type', '')
                    if event_type in {
                        'response.reasoning_summary_text.delta',
                        'response.reasoning_text.delta',
                    }:
                        if yield_thinking and yield_progress_events:
                            delta_text = getattr(event, 'delta', '') or ''
                            if delta_text:
                                reasoning_buffer += delta_text
                                while True:
                                    newline_index = reasoning_buffer.find('\n')
                                    if newline_index == -1:
                                        break
                                    to_yield = reasoning_buffer[
                                        :newline_index + 1
                                    ]
                                    yield _reasoning_progress_event(
                                        f'Reasoning: {to_yield.strip()}',
                                        status='delta',
                                    )
                                    reasoning_buffer = reasoning_buffer[
                                        newline_index + 1:
                                    ]
                                if len(reasoning_buffer) > 160:
                                    yield _reasoning_progress_event(
                                        f'Reasoning: {reasoning_buffer.strip()}',
                                        status='delta',
                                    )
                                    reasoning_buffer = ''
                        continue

                    if event_type in {
                        'response.reasoning_summary_text.done',
                        'response.reasoning_text.done',
                    }:
                        if (
                            yield_thinking
                            and yield_progress_events
                            and reasoning_buffer.strip()
                        ):
                            yield _reasoning_progress_event(
                                f'Reasoning: {reasoning_buffer.strip()}',
                                status='delta',
                            )
                            reasoning_buffer = ''
                        continue

                    if event_type == 'response.output_text.delta':
                        delta_text = getattr(event, 'delta', '') or ''
                        if not delta_text:
                            continue

                        if reasoning_active:
                            if reasoning_buffer.strip():
                                yield _reasoning_progress_event(
                                    f'Reasoning: {reasoning_buffer.strip()}',
                                    status='delta',
                                )
                                reasoning_buffer = ''
                            yield _reasoning_progress_event(
                                _describe_reasoning_progress(completed=True),
                                status='completed',
                            )
                            reasoning_active = False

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
                        continue

                    if event_type == 'response.completed':
                        terminal_response = getattr(event, 'response', None)
                        terminal_event_type = event_type
                        continue

                    if event_type in {'response.failed', 'response.incomplete'}:
                        terminal_response = getattr(event, 'response', None)
                        terminal_event_type = event_type
                        continue

                    if event_type == 'response.error':
                        response_error_event = event
                        terminal_event_type = event_type

                if line_buffer:
                    yield await _render_chunk(line_buffer, template_expender)
                    emitted_output = True

                if terminal_response is None:
                    raise RuntimeError(
                        'Responses stream ended without a completed response.'
                    )

                if terminal_event_type in {'response.failed', 'response.incomplete'}:
                    function_calls_this_turn = _extract_response_function_calls(
                        terminal_response
                    )
                    if (
                        not function_calls_this_turn
                        and not turn_response_text.strip()
                    ):
                        raise RuntimeError(
                            _describe_response_terminal_issue(
                                terminal_event_type,
                                terminal_response,
                                response_error_event,
                            )
                        )
                elif terminal_event_type == 'response.error':
                    raise RuntimeError(
                        _describe_response_terminal_issue(
                            terminal_event_type,
                            terminal_response,
                            response_error_event,
                        )
                    )

                response_text += turn_response_text
                usage_metadata = getattr(terminal_response, 'usage', None)
                if not function_calls_this_turn:
                    function_calls_this_turn = _extract_response_function_calls(
                        terminal_response
                    )
                if reasoning_active and (
                    function_calls_this_turn or turn_response_text.strip()
                ):
                    if reasoning_buffer.strip():
                        yield _reasoning_progress_event(
                            f'Reasoning: {reasoning_buffer.strip()}',
                            status='delta',
                        )
                        reasoning_buffer = ''
                    yield _reasoning_progress_event(
                        _describe_reasoning_progress(completed=True),
                        status='completed',
                    )
                    reasoning_active = False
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
                f'FCs={len(function_calls_this_turn)} '
                f'elapsed={elapsed:.3f}s'
            )

        if usage_metadata is not None:
            _, _, total_token_count = _usage_fields(usage_metadata)
            if total_token_count is None:
                total_token_count = 0

        if function_calls_this_turn:
            if yield_tools and DEBUG:
                yield '\n<tools>\n'

            tool_invocations: list[
                tuple[str, str, dict[str, Any], str, Any]
            ] = []
            for index, function_call in enumerate(function_calls_this_turn):
                function_name = _function_call_value(
                    function_call,
                    'name',
                    '',
                ) or ''
                function_args_text = (
                    _function_call_value(function_call, 'arguments', '{}')
                    or '{}'
                )
                function_id = (
                    _function_call_value(function_call, 'call_id')
                    or f'call_{iteration}_{index}'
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

                tool_invocations.append(
                    (
                        function_id,
                        function_name,
                        function_args,
                        function_args_text,
                        function_call,
                    )
                )

            tool_tasks = [
                asyncio.create_task(
                    _execute_tool_call_with_index(
                        index,
                        function_name,
                        tool_map.get(function_name),
                        function_args,
                    )
                )
                for index, (
                    _function_id,
                    function_name,
                    function_args,
                    _function_args_text,
                    _function_call,
                ) in enumerate(tool_invocations)
            ]
            tool_results: list[Any] = [None] * len(tool_invocations)
            for (
                function_id,
                function_name,
                function_args,
                _function_args_text,
                _function_call,
            ) in tool_invocations:
                if yield_progress_events:
                    yield _tool_progress_event(
                        function_id=function_id,
                        function_name=function_name,
                        function_args=function_args,
                    )

            for completed_task in asyncio.as_completed(tool_tasks):
                result_index, result = await completed_task
                tool_results[result_index] = result
                if yield_progress_events:
                    function_id, function_name, function_args = (
                        tool_invocations[result_index][:3]
                    )
                    yield _tool_progress_event(
                        function_id=function_id,
                        function_name=function_name,
                        function_args=function_args,
                        completed=True,
                        result=result,
                    )

            pending_outputs: list[dict[str, Any]] = []
            for (
                function_id,
                function_name,
                _function_args,
                _function_args_text,
                _function_call,
            ), result in zip(tool_invocations, tool_results):
                if yield_tools and DEBUG:
                    yield f'= {result}\n'

                pending_outputs.append(
                    {
                        'type': 'function_call_output',
                        'call_id': function_id,
                        'output': _serialize_tool_result(
                            result,
                            tool_name=function_name,
                        ),
                    }
                )

            if yield_tools and DEBUG:
                yield '</tools>\n'

            function_call_items = [
                _function_call_input_item(
                    function_call,
                    call_id=function_id,
                    name=function_name,
                    arguments=function_args_text,
                )
                for (
                    function_id,
                    function_name,
                    _function_args,
                    function_args_text,
                    function_call,
                ) in tool_invocations
            ]
            pending_input.extend(function_call_items)
            pending_input.extend(pending_outputs)
            continue

        break

    if state is not None:
        state.response_text = response_text
        state.usage_metadata = usage_metadata
        state.total_token_count = total_token_count


async def _refine_query_with_llm(prompt: str, as_json: bool = False) -> str:
    proxy = os.getenv('AZURE_OPENAI_PROXY')
    if proxy:
        os.environ['ALL_PROXY'] = proxy
    client = get_client()
    request_kwargs: dict[str, Any] = {
        'model': AZURE_OPENAI_DEPLOYMENT_FAST,
        'input': prompt,
        'temperature': 0.7,
        'top_p': 0.95,
        'max_output_tokens': 8192,
    }
    if as_json:
        request_kwargs['text'] = {'format': {'type': 'json_object'}}
    try:
        response = await client.responses.create(**request_kwargs)
    finally:
        if proxy:
            os.environ.pop('ALL_PROXY', None)
    return getattr(response, 'output_text', None) or ''


async def refine_query(
    query: str,
    *,
    allow_original_language: bool = False,
) -> List[str]:
    try:
        json_text = await _refine_query_with_llm(
            build_refine_query_prompt(
                query,
                key_words_count=KEY_WORDS_COUNT,
                allow_original_language=allow_original_language,
            ),
            as_json=True,
        )
        data = json.loads(json_text)
        if isinstance(data, list):
            return normalize_topic_items(data)
        if isinstance(data, dict):
            topics = data.get('topics')
            if topics is None:
                topics = data.get('items')
            if topics is None:
                topics = data.get('keywords')
            if topics is None:
                topics = data.get('sentences')
            return normalize_topic_items(topics or [])
        return normalize_topic_items([query])
    except Exception as exc:
        logger.warning('Failed to refine query; using original topic: %s', exc)
        return normalize_topic_items([query])


__all__ = [
    'AZURE_OPENAI_API_VERSION',
    'AZURE_OPENAI_DEPLOYMENT',
    'AZURE_OPENAI_DEPLOYMENT_FAST',
    'AZURE_OPENAI_ENDPOINT',
    'ChatProgressEvent',
    'ChatResponseState',
    'DEBUG',
    'DEFAULT_AZURE_OPENAI_API_VERSION',
    'DEFAULT_AZURE_OPENAI_DEPLOYMENT',
    'DEFAULT_AZURE_OPENAI_DEPLOYMENT_FAST',
    'MODEL_LLM',
    'MODEL_MAX_RETRY_ATTEMPTS',
    '_build_responses_tool_specs',
    '_build_tool_list',
    '_call_with_model_retries',
    '_convert_contents_to_input_items',
    '_execute_tool_call',
    '_sleep_before_retry',
    'build_contents',
    'generate',
    'get_client',
    'log_usage',
    'refine_query',
    'register_tool',
    'resolve_azure_api_key',
    'stream_chat_response',
    'tools',
]
