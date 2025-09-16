import asyncio
import concurrent.futures
import functools
import inspect
import os
import traceback

from google import genai
from google.genai import types
from typing import Callable
from .session import get_or_create_session, get_chat_history, add_chat_history

MODEL_GEMINI = "gemini-2.5-flash"
# MODEL_GEMINI = "gemini-2.5-flash-lite"
GEMMA_MODEL = "gemma-3-27b-it"
GEMINI_MAX_INPUT_TOKENS = 1048576
GEMINI_MAX_OUTPUT_TOKENS = 65535
client = None
tools = []

# Chat instance manager for session-based conversations
_chat_instances = {}


def get_client():
    global client
    if not client:
        client = genai.Client(api_key=os.environ.get("GEMINI_API_KEY"))
    return client


def generate(prompt, json=False, model=MODEL_GEMINI):
    _client = get_client()
    contents = [
        types.Content(
            role="user",
            parts=[types.Part.from_text(text=prompt)],
        ),
    ]
    generate_content_config = types.GenerateContentConfig(
        # temperature=1,
        temperature=0.7,
        top_p=0.95,
        top_k=64,
        # max_output_tokens=8192,
        max_output_tokens=GEMINI_MAX_OUTPUT_TOKENS,
        response_mime_type="application/json" if json else "text/plain",
    )
    res = ''
    for chunk in _client.models.generate_content_stream(
        model=model,
        contents=contents,
        config=generate_content_config,
    ):
        # print(chunk.text, end="")
        res += chunk.text or ''
    return res


def generate_gemma(prompt, json=False):
    return generate(prompt, json=False, model=GEMMA_MODEL)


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
    return f'Success! The input is: {str_arg}.'


def create_chat(system_instruction: str = None):
    """Create a new chat instance with optional system instruction.

    Args:
        system_instruction: Optional system instruction to guide the model's behavior.

    Returns:
        A new chat instance.
    """
    _client = get_client()
    config = {
        "tools": tools,
        "tool_config": {"function_calling_config": {"mode": "AUTO"}},
        # "temperature": 1,
        "temperature": 0.7,
        "top_p": 0.95,
        "top_k": 64,
        # "max_output_tokens": 8192,
        "max_output_tokens": 65535,
    }

    if system_instruction:
        config["system_instruction"] = system_instruction

    return _client.chats.create(
        model=MODEL_GEMINI,
        config=config
    )
    # response = chat.send_message(prompt)
    # text = getattr(response, 'text', str(response))


def get_or_create_chat(session_id: str = None, system_instruction: str = None):
    """Get or create a chat instance for the given session ID.

    Args:
        session_id: The session ID (context_id or task_id). If None, creates a new chat.
        system_instruction: Optional system instruction to guide the model's behavior.

    Returns:
        A chat instance for the session.
    """
    if session_id is None:
        # No session ID, create a new chat instance
        return create_chat(system_instruction)

    if session_id not in _chat_instances:
        # Create a new chat instance for this session
        _chat_instances[session_id] = create_chat(system_instruction)
        print(f'Created new chat instance for session: {session_id}')
    else:
        print(f'Using existing chat instance for session: {session_id}')

    return _chat_instances[session_id]


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    register_tool(tool_test)
    chat = create_chat()
    for chunk in chat.send_message_stream("Use the tool_test function to test the tool call."):
        print(chunk.text or '', end='', flush=True)
    print('\nDone!')


__all__ = [
    "create_chat",
    "get_or_create_chat",
    "generate_gemma",
    "generate",
    "register_tool",
]
