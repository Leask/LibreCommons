import asyncio
import concurrent.futures
import functools
import inspect
import os
import traceback
import uuid

from google import genai
from google.genai import types
from typing import Callable, Optional, Dict  # Dict is in use

from auth.gemini import current_gemini_token
from .session import get_or_create_session, get_chat_history, add_chat_history

MODEL_GEMINI = "gemini-2.5-flash"
# MODEL_GEMINI = "gemini-2.5-flash-lite"
GEMMA_MODEL = "gemma-3-27b-it"
GEMINI_MAX_INPUT_TOKENS = 1048576 * 0.7
GEMINI_MAX_OUTPUT_TOKENS = 65535

tools = []
_default_client: Optional[genai.Client] = None

# Shared default sampling config used across requests
DEFAULT_SAMPLING = {
    # temperature=1,
    "temperature": 0.7,
    "top_p": 0.95,
    "top_k": 64,
    # max_output_tokens=8192,
    "max_output_tokens": GEMINI_MAX_OUTPUT_TOKENS,
    # "thinking_config": { "include_thoughts": True }
}

# Chat instance manager for session-based conversations
_chat_instances = {}


def _resolve_api_key(explicit_token: Optional[str]) -> str:
    if explicit_token:
        return explicit_token

    env_token = os.environ.get("GEMINI_API_KEY")
    if not env_token:
        raise RuntimeError(
            "GEMINI_API_KEY environment variable is not set and no gemini_token was provided."
        )
    return env_token


def get_client(gemini_token: Optional[str] = None) -> genai.Client:
    """Return a Gemini client for the provided token (or default API key)."""

    global _default_client

    normalized_token = gemini_token.strip() if gemini_token else None
    if normalized_token:
        # Do not cache caller-provided tokens to avoid retaining user credentials.
        return genai.Client(api_key=normalized_token)

    active_token = current_gemini_token.get()
    if active_token:
        return genai.Client(api_key=active_token)

    if _default_client is None:
        api_key = _resolve_api_key(None)
        _default_client = genai.Client(api_key=api_key)

    return _default_client


def generate(prompt, json=False, model=MODEL_GEMINI, gemini_token: Optional[str] = None):
    _client = get_client(gemini_token)
    contents = [
        types.Content(
            role="user",
            parts=[types.Part.from_text(text=prompt)],
        ),
    ]
    generate_content_config = types.GenerateContentConfig(
        **DEFAULT_SAMPLING,
        response_mime_type="application/json" if json else "text/plain",
    )
    res = ''
    usage_metadata = None
    for chunk in _client.models.generate_content_stream(
        model=model,
        contents=contents,
        config=generate_content_config,
    ):
        # print(chunk.text, end="")
        res += chunk.text or ''
        usage = getattr(chunk, "usage_metadata", None)
        if usage is not None:
            usage_metadata = usage
    if usage_metadata is not None:
        print(
            "[Gemini usage] generate",
            f"prompt_tokens={usage_metadata.prompt_token_count}",
            f"response_tokens={usage_metadata.candidates_token_count}",
            f"total_tokens={usage_metadata.total_token_count}",
        )
    return res


def generate_gemma(prompt, json=False, gemini_token: Optional[str] = None):
    return generate(prompt, json=json, model=GEMMA_MODEL, gemini_token=gemini_token)


def _run_async_in_sync(coro):
    """Run an async coroutine and return its result from sync context.

    Simple and reliable approach: always use a new thread with its own event loop.
    This avoids all the complexity of detecting event loop states.
    """
    def run_in_new_thread():
        # Create a completely new event loop in this thread
        new_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(new_loop)
        try:
            return new_loop.run_until_complete(coro)
        except Exception as e:
            print(f"Error in async tool execution: {e}")
            print(f"Traceback: {traceback.format_exc()}")
            # Return a default error response instead of raising
            return f"Tool execution failed: {str(e)}"
        finally:
            new_loop.close()

    # Always run in a separate thread to avoid event loop conflicts
    try:
        with concurrent.futures.ThreadPoolExecutor() as executor:
            future = executor.submit(run_in_new_thread)
            return future.result()
    except Exception as e:
        print(f"Error in thread execution: {e}")
        return f"Tool execution failed: {str(e)}"


def register_tool(func: Callable):
    """Register a tool function.

    If the provided function is async, wrap it in a sync shim so that
    Google GenAI automatic function calling (which requires sync callables)
    can invoke it.
    """
    if asyncio.iscoroutinefunction(func):
        async_func = func

        @functools.wraps(async_func)
        def _sync_wrapper(*args, **kwargs):
            coro = async_func(*args, **kwargs)
            return _run_async_in_sync(coro)
        try:
            _sync_wrapper.__signature__ = inspect.signature(async_func)
        except (TypeError, ValueError):
            pass
        try:
            _sync_wrapper.__annotations__ = getattr(async_func, "__annotations__", {})
        except Exception:
            pass
        tools.append(_sync_wrapper)
    else:
        tools.append(func)
    return tools


def tool_test(str_arg: str) -> str:
    """Returns the tool call test result.

    Args:
      str_arg: The arg to test, type is string, generate a random string to test.
    """
    # print('[tool_test]: ', str_arg)
    return f'Success! The input is: {str_arg}.'


def estimate_tokens(text: str) -> int:
    """Simple token estimation for text.

    Args:
        text: Text to estimate tokens for

    Returns:
        Estimated token count
    """
    # Simple estimation: roughly 4 characters per token
    return len(text) // 4


def send(
    session_id: str,
    message: str,
    system_instruction: Optional[str] = None,
    yield_thinking: bool = False,
    yield_tools: bool = False,
    *,
    gemini_token: Optional[str] = None,
    template_expender: Optional[Callable[[str], str]] = None,
):
    """
    Send a message to the agent with session management.

    Args:
        session_id: UUID string of the session
        message: User's message

    Yields:
        Generator of response chunks
    """
    # 1. Get or create session
    session = get_or_create_session(session_id)
    if not session:
        raise Exception("Unable to get or create session")

    # 2. Get chat history
    history = get_chat_history(session_id)

    # 3. Calculate tokens and prepare context
    current_message_tokens = estimate_tokens(message)
    reserved_tokens = current_message_tokens
    if system_instruction:
        reserved_tokens += estimate_tokens(system_instruction)
    max_context_tokens = max(0, GEMINI_MAX_OUTPUT_TOKENS - reserved_tokens)

    # Build conversation context
    contents = []

    # Add history if available (from most recent to oldest), only include full turns
    if history:
        used_tokens = 0
        # Reverse history to start from most recent
        for record in reversed(history):
            user_tokens = estimate_tokens(record.user_message)
            assistant_tokens = estimate_tokens(record.agent_message)
            turn_tokens = user_tokens + assistant_tokens
            # Only include the turn if both user+assistant fit together
            if used_tokens + turn_tokens > max_context_tokens:
                break
            # Insert as a pair at the beginning to keep overall chronological order
            contents.insert(0, types.Content(
                role="model",
                parts=[types.Part.from_text(text=record.agent_message)]
            ))
            contents.insert(0, types.Content(
                role="user",
                parts=[types.Part.from_text(text=record.user_message)]
            ))
            used_tokens += turn_tokens

    # Add current user message
    contents.append(types.Content(
        role="user",
        parts=[types.Part.from_text(text=message)]
    ))

    # 4. Send message with tools
    _client = get_client(gemini_token)
    if system_instruction:
        config = types.GenerateContentConfig(
            **DEFAULT_SAMPLING,
            tools=tools,
            tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="AUTO")),
            system_instruction=system_instruction,
        )
    else:
        config = types.GenerateContentConfig(
            **DEFAULT_SAMPLING,
            tools=tools,
            tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="AUTO")),
        )

    # 5. Process streaming response
    response_text = ""
    thinking_open = False
    usage_metadata = None
    line_buffer = ""
    try:
        for chunk in _client.models.generate_content_stream(
            model=MODEL_GEMINI, contents=contents, config=config
        ):
            usage = getattr(chunk, "usage_metadata", None)
            if usage is not None:
                usage_metadata = usage
            if yield_tools:
                fc_list = getattr(chunk, 'function_calls', None)
                if isinstance(fc_list, list):
                    for fc in fc_list:
                        name = getattr(fc, 'name', None) or (fc.get('name') if isinstance(fc, dict) else None)
                        args = getattr(fc, 'args', None) or (fc.get('args') if isinstance(fc, dict) else {})
                        tools_str = f"\n<tools>\nƒ {name}"
                        for arg in args.keys():
                            tools_str += f"\n- {arg}: {args[arg]}"
                        tools_str += "\n</tools>\n"
                        yield tools_str
            cands = getattr(chunk, 'candidates', None)
            if isinstance(cands, list) and cands:
                for cand in cands:
                    content = getattr(cand, 'content', None)
                    parts = getattr(content, 'parts', None) if content is not None else None
                    if isinstance(parts, list) and parts:
                        for p in parts:
                            p_text = getattr(p, 'text', None)
                            p_thought = getattr(p, 'thought', False)
                            if not p_text:
                                continue
                            if yield_thinking and p_thought and not thinking_open:
                                yield "\n<think>\n"
                                thinking_open = True
                            elif not p_thought:
                                if yield_thinking and thinking_open:
                                    yield "\n</think>\n\n"
                                    thinking_open = False
                                response_text += p_text
                                line_buffer += p_text
                                while True:
                                    newline_index = line_buffer.find("\n")
                                    if newline_index == -1:
                                        break
                                    yield template_expender(line_buffer[:newline_index + 1]) \
                                        if template_expender else line_buffer[:newline_index + 1]
                                    line_buffer = line_buffer[newline_index + 1:]
                                break
                            if p_thought:
                                yield p_text
                                break

    except Exception as e:
        yield f"Error: {str(e)}"
    finally:
        if line_buffer:
            yield expand_placeholders(line_buffer)
        if usage_metadata is not None:
            print(
                "[Gemini usage] send",
                f"session_id={session_id}",
                f"prompt_tokens={usage_metadata.prompt_token_count}",
                f"response_tokens={usage_metadata.candidates_token_count}",
                f"total_tokens={usage_metadata.total_token_count}",
            )
            # Save conversation to history
            if response_text:
                add_chat_history(
                    session_id=session_id,
                    user_message=message,
                    agent_message=response_text,
                    token=usage_metadata.total_token_count
                )


def send_sync(
    session_id: str,
    message: str,
    system_instruction: Optional[str] = None,
    yield_thinking: bool = False,
    yield_tools: bool = False,
    *,
    gemini_token: Optional[str] = None,
):
    """
    Send a message to the agent with session management.
    """
    response_text = ""
    for chunk in send(
        session_id,
        message,
        system_instruction,
        yield_thinking,
        yield_tools,
        gemini_token=gemini_token,
    ):
        response_text += chunk
    return response_text


if __name__ == "__main__":
    """
    > python -m handler.agent
    """
    from dotenv import load_dotenv
    load_dotenv()

    # Register a demo tool
    register_tool(tool_test)

    # Pick a session id (can be provided via env or generated)
    session_id = os.getenv("TEST_SESSION_ID") or str(uuid.uuid4())
    print(f"Session: {session_id}")

    # Optional system instruction
    sys_inst = os.getenv("TEST_SYSTEM_INSTRUCTION") or "You are a helpful assistant. Keep answers concise."

    # Send a demo message; encourage the model to call the tool
    prompt = "Please greet the user and, if needed, call tool_test with str_arg='hello' show me the raw tool response."
    try:
        for chunk in send(session_id, prompt, system_instruction=sys_inst):
            print(chunk or '', end='', flush=True)
    except Exception as e:
        print(f"\nError running send(): {e}")
    finally:
        print('\nDone!')


__all__ = [
    "generate_gemma",
    "generate",
    "register_tool",
    "send_sync",
    "send",
]
