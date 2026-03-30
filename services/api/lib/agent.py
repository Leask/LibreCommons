import asyncio
import inspect
import json
import os
import random
import traceback
import uuid

from collections.abc import AsyncIterator, Callable
from typing import Any, Optional

import httpx
import openai

from pydantic import BaseModel, Field, create_model

from .azure_openai import (
    AZURE_OPENAI_DEPLOYMENT,
    AZURE_OPENAI_WEB_SEARCH_DEPLOYMENT,
    get_azure_client,
)
from .session import (
    add_chat_history_async,
    get_chat_history_async,
    get_or_create_session_async,
)

MODEL_LLM = os.environ.get('AZURE_OPENAI_DEPLOYMENT', AZURE_OPENAI_DEPLOYMENT)
DEBUG = os.environ.get('DEBUG', 'false').lower() == 'true'
MODEL_MAX_INPUT_TOKENS = 1048576 * 0.7
MODEL_MAX_OUTPUT_TOKENS = 65535
MODEL_MAX_RETRY_ATTEMPTS = max(
    1,
    int(os.getenv('AZURE_OPENAI_MAX_RETRY_ATTEMPTS', '4')),
)
MODEL_RETRY_BASE_SECONDS = max(
    0.0,
    float(os.getenv('AZURE_OPENAI_RETRY_BASE_SECONDS', '1.0')),
)
MODEL_RETRY_MAX_SECONDS = max(
    0.0,
    float(os.getenv('AZURE_OPENAI_RETRY_MAX_SECONDS', '8.0')),
)

tools: list[Callable[..., Any]] = []

DEFAULT_SAMPLING = {
    'temperature': 0.3,
    'top_p': 0.95,
    'max_completion_tokens': MODEL_MAX_OUTPUT_TOKENS,
}


def get_client(gemini_token: Optional[str] = None):
    return get_azure_client(gemini_token)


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

    return any(
        marker in text
        for marker in ('RATE LIMIT', 'RESOURCE_EXHAUSTED', 'UNAVAILABLE')
    ) or isinstance(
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
        f'[Azure OpenAI retry] {label} '
        f'attempt={next_attempt}/{MODEL_MAX_RETRY_ATTEMPTS} '
        f'delay={delay:.2f}s reason={exc}',
        flush=True,
    )
    await asyncio.sleep(delay)


async def _call_with_model_retries(label: str, operation: Callable[[], Any]) -> Any:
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
        return ''.join(parts)
    return ''


def _usage_fields(usage: Any) -> tuple[Optional[int], Optional[int], Optional[int]]:
    if usage is None:
        return None, None, None
    prompt_tokens = getattr(usage, 'prompt_tokens', None)
    completion_tokens = getattr(usage, 'completion_tokens', None)
    total_tokens = getattr(usage, 'total_tokens', None)
    return prompt_tokens, completion_tokens, total_tokens


async def generate(
    prompt: str,
    json: bool = False,
    model: str = MODEL_LLM,
    gemini_token: Optional[str] = None,
) -> str:
    client = get_client(gemini_token)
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
    prompt_tokens, completion_tokens, total_tokens = _usage_fields(
        getattr(response, 'usage', None),
    )
    if total_tokens is not None:
        print(
            '[Azure OpenAI usage] generate',
            f'prompt_tokens={prompt_tokens}',
            f'response_tokens={completion_tokens}',
            f'total_tokens={total_tokens}',
        )
    return _message_text(response.choices[0].message.content)


def register_tool(func: Callable[..., Any]):
    """Register a tool function and keep the registry unique by name."""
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
    """Returns the tool call test result.

    Args:
      str_arg: The arg to test, type is string, generate a random string to test.
    """
    return f'Success! The input is: {str_arg}.'


def estimate_tokens(text: str) -> int:
    """Simple token estimation for text."""
    return len(text) // 4


def _normalize_session_id(session_id: Optional[str]) -> str:
    return session_id or str(uuid.uuid4())


def _build_messages(
    history: list[Any],
    message: str,
    system_instruction: Optional[str] = None,
) -> list[dict[str, Any]]:
    current_message_tokens = estimate_tokens(message)
    max_context_tokens = max(
        0,
        MODEL_MAX_INPUT_TOKENS - current_message_tokens,
    )
    messages: list[dict[str, Any]] = []
    used_tokens = 0

    if system_instruction:
        messages.append({'role': 'system', 'content': system_instruction})

    for record in reversed(history):
        user_tokens = estimate_tokens(record.user_message)
        assistant_tokens = estimate_tokens(record.agent_message)
        turn_tokens = user_tokens + assistant_tokens
        if used_tokens + turn_tokens > max_context_tokens:
            break
        messages.insert(
            1 if system_instruction else 0,
            {'role': 'assistant', 'content': record.agent_message},
        )
        messages.insert(
            1 if system_instruction else 0,
            {'role': 'user', 'content': record.user_message},
        )
        used_tokens += turn_tokens

    messages.append({'role': 'user', 'content': message})
    return messages


async def _run_grounded_search(
    query: str,
    gemini_token: Optional[str] = None,
) -> str:
    client = get_client(gemini_token)
    response = await _call_with_model_retries(
        'web_search',
        lambda: client.responses.create(
            model=AZURE_OPENAI_WEB_SEARCH_DEPLOYMENT,
            tools=[{'type': 'web_search'}],
            tool_choice='auto',
            input=query,
        ),
    )
    usage = getattr(response, 'usage', None)
    prompt_tokens, completion_tokens, total_tokens = _usage_fields(usage)
    if total_tokens is not None:
        print(
            '[Azure OpenAI usage] web_search',
            f'prompt_tokens={prompt_tokens}',
            f'response_tokens={completion_tokens}',
            f'total_tokens={total_tokens}',
        )
    return getattr(response, 'output_text', None) or ''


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


def _build_tool_param_model(func: Callable[..., Any]) -> type[BaseModel]:
    signature = inspect.signature(func)
    _, param_docs = _docstring_sections(func)
    fields: dict[str, tuple[Any, Any]] = {}

    for name, param in signature.parameters.items():
        annotation = (
            param.annotation
            if param.annotation is not inspect.Signature.empty
            else Any
        )
        description = param_docs.get(name) or f'Parameter `{name}`.'
        if param.default is inspect.Signature.empty:
            default = Field(..., description=description)
        else:
            default = Field(param.default, description=description)
        fields[name] = (annotation, default)

    model_name = f'{func.__name__.title().replace("_", "")}ToolParams'
    return create_model(model_name, **fields)


def _build_openai_tool_specs(
    gemini_token: Optional[str] = None,
) -> tuple[list[dict[str, Any]], dict[str, Callable[..., Any]]]:
    configured_tools = _build_tool_list(gemini_token)
    tool_specs: list[dict[str, Any]] = []
    tool_map: dict[str, Callable[..., Any]] = {}

    for tool in configured_tools:
        tool_name = getattr(tool, '__name__', None)
        if not tool_name:
            continue
        description, _ = _docstring_sections(tool)
        param_model = _build_tool_param_model(tool)
        tool_specs.append(
            openai.pydantic_function_tool(
                param_model,
                name=tool_name,
                description=description or None,
            )
        )
        tool_map[tool_name] = tool

    return tool_specs, tool_map


async def _prepare_request(
    session_id: Optional[str],
    message: str,
    system_instruction: Optional[str] = None,
) -> tuple[str, list[dict[str, Any]]]:
    normalized_session_id = _normalize_session_id(session_id)
    session = await get_or_create_session_async(normalized_session_id)
    if not session:
        raise RuntimeError('Unable to get or create session')

    history = await get_chat_history_async(normalized_session_id)
    messages = _build_messages(history, message, system_instruction)
    return normalized_session_id, messages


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


def _log_usage(label: str, usage: Any, session_id: Optional[str] = None) -> None:
    prompt_tokens, completion_tokens, total_tokens = _usage_fields(usage)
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


def _serialize_tool_result(result: Any) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, (dict, list, tuple, int, float, bool)) or result is None:
        try:
            return json.dumps(result, ensure_ascii=False)
        except TypeError:
            pass
    return str(result)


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
    template_expender: Optional[Callable[[str], Any]] = None,
) -> AsyncIterator[str]:
    del yield_thinking

    normalized_session_id, messages = await _prepare_request(
        session_id,
        message,
        system_instruction=system_instruction,
    )
    client = get_client(gemini_token)
    tool_specs, tool_map = _build_openai_tool_specs(gemini_token)

    response_text = ''
    session_tokens_usage = 0
    usage = None

    try:
        iteration = 0
        while True:
            iteration += 1
            if DEBUG:
                print(
                    f'\n[Agent send] Iteration {iteration}, '
                    f'message turns: {len(messages)}'
                )

            attempt = 0
            while True:
                attempt += 1
                emitted_output = False
                line_buffer = ''
                turn_response_text = ''
                turn_usage = None
                tool_calls_acc: dict[int, dict[str, str]] = {}

                try:
                    stream = await client.chat.completions.create(
                        model=MODEL_LLM,
                        messages=messages,
                        tools=tool_specs or openai.NOT_GIVEN,
                        tool_choice='auto' if tool_specs else openai.NOT_GIVEN,
                        parallel_tool_calls=True if tool_specs else openai.NOT_GIVEN,
                        stream=True,
                        stream_options={'include_usage': True},
                        **DEFAULT_SAMPLING,
                    )

                    async for chunk in stream:
                        if getattr(chunk, 'usage', None) is not None:
                            turn_usage = chunk.usage

                        for choice in chunk.choices or []:
                            delta = getattr(choice, 'delta', None)
                            if delta is None:
                                continue

                            delta_content = getattr(delta, 'content', None) or ''
                            if delta_content:
                                turn_response_text += delta_content
                                line_buffer += delta_content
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
                                        line_buffer = line_buffer[newline_index + 1:]
                                elif len(line_buffer) > 100:
                                    yield await _render_chunk(
                                        line_buffer,
                                        template_expender,
                                    )
                                    emitted_output = True
                                    line_buffer = ''

                            for tool_call in getattr(delta, 'tool_calls', None) or []:
                                index = getattr(tool_call, 'index', None)
                                if index is None:
                                    continue
                                acc = tool_calls_acc.setdefault(
                                    index,
                                    {
                                        'id': '',
                                        'name': '',
                                        'arguments': '',
                                    },
                                )
                                tool_id = getattr(tool_call, 'id', None)
                                if tool_id:
                                    acc['id'] = tool_id
                                function = getattr(tool_call, 'function', None)
                                if function is not None:
                                    name = getattr(function, 'name', None)
                                    if name:
                                        acc['name'] = name
                                    arguments = getattr(function, 'arguments', None)
                                    if arguments:
                                        acc['arguments'] += arguments

                    if line_buffer:
                        yield await _render_chunk(line_buffer, template_expender)
                        emitted_output = True

                    usage = turn_usage
                    response_text += turn_response_text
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

            function_calls_this_turn = [
                call for _, call in sorted(tool_calls_acc.items())
                if call.get('name')
            ]
            if usage is not None:
                session_tokens_usage = getattr(usage, 'total_tokens', 0) or 0

            if function_calls_this_turn:
                assistant_tool_calls = []
                for function_call in function_calls_this_turn:
                    assistant_tool_calls.append(
                        {
                            'id': function_call['id'] or f'call_{uuid.uuid4().hex}',
                            'type': 'function',
                            'function': {
                                'name': function_call['name'],
                                'arguments': function_call['arguments'] or '{}',
                            },
                        }
                    )

                messages.append(
                    {
                        'role': 'assistant',
                        'content': turn_response_text or None,
                        'tool_calls': assistant_tool_calls,
                    }
                )

                if yield_tools and DEBUG:
                    yield '\n<tools>\n'

                for function_call in assistant_tool_calls:
                    function_name = function_call['function']['name']
                    raw_arguments = function_call['function']['arguments'] or '{}'
                    try:
                        function_args = json.loads(raw_arguments)
                    except json.JSONDecodeError:
                        function_args = {}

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

                    result_text = _serialize_tool_result(result)

                    if yield_tools and DEBUG:
                        yield f'= {result_text}\n'

                    messages.append(
                        {
                            'role': 'tool',
                            'tool_call_id': function_call['id'],
                            'content': result_text,
                        }
                    )

                if yield_tools and DEBUG:
                    yield '</tools>\n'

                continue

            break
    except Exception as exc:
        print(f'Error in send: {exc}')
        print(f'Traceback: {traceback.format_exc()}')
        yield f'Error in agent: {exc}'

    _log_usage('send', usage, normalized_session_id)
    if response_text:
        await add_chat_history_async(
            session_id=normalized_session_id,
            user_message=message,
            agent_message=response_text,
            token=session_tokens_usage,
        )


async def _demo() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    register_tool(tool_test)

    session_id = os.getenv('TEST_SESSION_ID') or str(uuid.uuid4())
    print(f'Session: {session_id}')

    system_instruction = os.getenv('TEST_SYSTEM_INSTRUCTION') or (
        'You are a helpful assistant. Keep answers concise.'
    )
    prompt = (
        "Please greet the user and, if needed, call tool_test with "
        "str_arg='hello' show me the raw tool response."
    )

    try:
        async for chunk in send(
            session_id,
            prompt,
            system_instruction=system_instruction,
        ):
            print(chunk or '', end='', flush=True)
    except Exception as exc:
        print(f'\nError running send(): {exc}')
    finally:
        print('\nDone!')


if __name__ == '__main__':
    asyncio.run(_demo())


__all__ = [
    'generate',
    'register_tool',
    'send_text',
    'send',
]
