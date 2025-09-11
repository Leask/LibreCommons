import os
import asyncio
import threading
import functools
import inspect

from google import genai
from google.genai import types
from typing import Callable

MODEL_GEMINI = "gemini-2.5-flash"
GEMMA_MODEL = "gemma-3-27b-it"

client = None
tools = []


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
        max_output_tokens=8192,
        # max_output_tokens=65536,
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

    Handles cases where an event loop is already running by spawning a new
    thread with its own event loop.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        result_container = {"value": None, "error": None}

        def _runner():
            new_loop = asyncio.new_event_loop()
            try:
                asyncio.set_event_loop(new_loop)
                result_container["value"] = new_loop.run_until_complete(coro)
            except Exception as exc:  # noqa: BLE001 - propagate to caller below
                result_container["error"] = exc
            finally:
                try:
                    new_loop.close()
                except Exception:
                    pass

        thread = threading.Thread(target=_runner, daemon=True)
        thread.start()
        thread.join()
        if result_container["error"] is not None:
            raise result_container["error"]
        return result_container["value"]
    else:
        new_loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(new_loop)
            return new_loop.run_until_complete(coro)
        finally:
            try:
                new_loop.close()
            except Exception:
                pass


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
            return _run_async_in_sync(async_func(*args, **kwargs))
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


def create_chat():
    _client = get_client()
    return _client.chats.create(
        model=MODEL_GEMINI,
        config={
            "tools": tools,
            "tool_config": {"function_calling_config": {"mode": "AUTO"}}
        }
    )
    # response = chat.send_message(prompt)
    # text = getattr(response, 'text', str(response))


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
    "generate_gemma",
    "generate",
    "register_tool",
]
