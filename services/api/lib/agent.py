import asyncio
import inspect
import os
import random
import traceback
import uuid

import httpx

from collections.abc import AsyncIterator, Callable
from typing import Any, Optional

try:
    from ..auth.gemini import current_gemini_token
except ImportError:  # pragma: no cover - script-mode fallback
    from auth.gemini import current_gemini_token
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from .session import (
    add_chat_history_async,
    get_chat_history_async,
    get_or_create_session_async,
)

MODEL_GEMINI = os.environ.get('MODEL_GEMINI', 'gemini-3-flash-preview')
DEBUG = os.environ.get('DEBUG', 'false').lower() == 'true'
GEMINI_MAX_INPUT_TOKENS = 1048576 * 0.7
GEMINI_MAX_OUTPUT_TOKENS = 65535
GEMINI_MAX_RETRY_ATTEMPTS = max(1, int(os.getenv('GEMINI_MAX_RETRY_ATTEMPTS', '4')))
GEMINI_RETRY_BASE_SECONDS = max(0.0, float(os.getenv('GEMINI_RETRY_BASE_SECONDS', '1.0')))
GEMINI_RETRY_MAX_SECONDS = max(0.0, float(os.getenv('GEMINI_RETRY_MAX_SECONDS', '8.0')))

tools: list[Callable[..., Any]] = []
_default_client: Optional[genai.Client] = None

DEFAULT_SAMPLING = {
    'temperature': 0.3,
    'top_p': 0.95,
    'top_k': 64,
    'max_output_tokens': GEMINI_MAX_OUTPUT_TOKENS,
}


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
    """Return a Gemini client for the provided token or default API key."""
    global _default_client

    normalized_token = gemini_token.strip() if gemini_token else None
    if normalized_token:
        return genai.Client(api_key=normalized_token)

    active_token = current_gemini_token.get()
    if active_token:
        return genai.Client(api_key=active_token)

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
        f'[Gemini retry] {label} attempt={next_attempt}/{GEMINI_MAX_RETRY_ATTEMPTS} '
        f'delay={delay:.2f}s reason={exc}',
        flush=True,
    )
    await asyncio.sleep(delay)


async def _call_with_model_retries(label: str, operation: Callable[[], Any]) -> Any:
    last_exc: Optional[Exception] = None
    for attempt in range(1, GEMINI_MAX_RETRY_ATTEMPTS + 1):
        try:
            result = operation()
            if inspect.isawaitable(result):
                return await result
            return result
        except Exception as exc:
            last_exc = exc
            if attempt >= GEMINI_MAX_RETRY_ATTEMPTS or not _is_retryable_model_error(exc):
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
    if usage_metadata is not None:
        print(
            '[Gemini usage] generate',
            f'prompt_tokens={usage_metadata.prompt_token_count}',
            f'response_tokens={usage_metadata.candidates_token_count}',
            f'total_tokens={usage_metadata.total_token_count}',
        )
    return response.text or ''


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


def _build_contents(history: list[Any], message: str) -> list[types.Content]:
    current_message_tokens = estimate_tokens(message)
    max_context_tokens = max(
        0, GEMINI_MAX_INPUT_TOKENS - current_message_tokens)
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
    usage_metadata = getattr(response, 'usage_metadata', None)
    _log_usage('google_search', usage_metadata)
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


async def _prepare_request(
    session_id: Optional[str],
    message: str,
) -> tuple[str, list[types.Content]]:
    normalized_session_id = _normalize_session_id(session_id)
    session = await get_or_create_session_async(normalized_session_id)
    if not session:
        raise RuntimeError('Unable to get or create session')

    history = await get_chat_history_async(normalized_session_id)
    contents = _build_contents(history, message)
    return normalized_session_id, contents


def _iter_chunk_parts(chunk: types.GenerateContentResponse) -> list[Any]:
    candidates = getattr(chunk, 'candidates', None)
    if not isinstance(candidates, list):
        return []

    parts: list[Any] = []
    for candidate in candidates:
        content = getattr(candidate, 'content', None)
        chunk_parts = getattr(content, 'parts', None)
        if chunk_parts:
            parts.extend(chunk_parts)
    return parts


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


def _log_usage(label: str, usage_metadata: Any, session_id: Optional[str] = None) -> None:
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
    normalized_session_id, contents = await _prepare_request(
        session_id,
        message,
    )
    client = get_client(gemini_token)

    configured_tools = _build_tool_list(gemini_token)
    config = _build_config(
        system_instruction,
        gemini_token=gemini_token,
    )
    tool_map = {
        tool.__name__: tool
        for tool in configured_tools
        if hasattr(tool, '__name__')
    }

    response_text = ''
    session_tokens_usage = 0
    usage_metadata = None

    try:
        iteration = 0
        while True:
            iteration += 1
            if DEBUG:
                print(
                    f'\n[Agent send] Iteration {iteration}, '
                    f'contents turns: {len(contents)}'
                )
                for index, content in enumerate(contents):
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
                        contents=contents,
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
                                    part, 'function_call', None)

                                if part_function_call:
                                    function_calls_this_turn.append(part_function_call)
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
                                        line_buffer = line_buffer[newline_index + 1:]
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
                session_tokens_usage = usage_metadata.total_token_count

            if function_calls_this_turn:
                contents.append(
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

                contents.append(
                    types.Content(role='user', parts=fn_response_parts)
                )
                continue

            break
    except Exception as exc:
        print(f'Error in send: {exc}')
        print(f'Traceback: {traceback.format_exc()}')
        yield f'Error in agent: {exc}'

    _log_usage('send', usage_metadata, normalized_session_id)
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
