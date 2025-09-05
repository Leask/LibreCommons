from google import genai
from google.genai import types
import os
import json
import asyncio
from typing import Dict, Any, List, Optional, Callable, AsyncGenerator, Union

MODEL_GEMINI = "gemini-2.5-flash"

# Tool function registry
TOOL_FUNCTIONS = {}

def register_tool(name: str, func: Callable):
    """Register a tool function"""
    TOOL_FUNCTIONS[name] = func

async def execute_tool_call(tool_call: types.FunctionCall) -> Dict[str, Any]:
    """Execute a tool call"""
    function_name = tool_call.name
    function_args = tool_call.args

    if function_name not in TOOL_FUNCTIONS:
        return {
            "error": f"Tool function '{function_name}' not found",
            "function_name": function_name
        }

    try:
        # Execute the tool function
        if asyncio.iscoroutinefunction(TOOL_FUNCTIONS[function_name]):
            result = await TOOL_FUNCTIONS[function_name](**function_args)
        else:
            result = TOOL_FUNCTIONS[function_name](**function_args)

        return {
            "result": result,
            "function_name": function_name
        }
    except Exception as e:
        return {
            "error": f"Tool execution failed: {str(e)}",
            "function_name": function_name
        }

async def _process_chunk(chunk, iteration: int, streaming: bool = False) -> tuple[str, list, str, list]:
    """Process a single chunk from the LLM response

    Returns:
        tuple: (response_text, tool_calls, thinking_text, yield_items)
    """
    response_text = ''
    tool_calls = []
    thinking_text = ''
    yield_items = []

    if chunk.text:
        response_text += chunk.text
        if streaming:
            yield_items.append({
                "type": "text",
                "content": chunk.text,
                "iteration": iteration
            })

    # Check for thinking content and tool calls
    if hasattr(chunk, 'candidates') and chunk.candidates:
        for candidate in chunk.candidates:
            if hasattr(candidate, 'content') and candidate.content:
                for part in candidate.content.parts:
                    if hasattr(part, 'text') and part.text:
                        # Check if this looks like thinking content
                        if part.text.strip().startswith(('Let me think', 'I need to', 'First,', 'Let me')):
                            thinking_text += part.text
                            if streaming:
                                yield_items.append({
                                    "type": "thinking",
                                    "content": part.text,
                                    "iteration": iteration
                                })

                    if hasattr(part, 'function_call') and part.function_call:
                        tool_calls.append(part.function_call)

    return response_text, tool_calls, thinking_text, yield_items

async def _handle_tool_calls(tool_calls: list, iteration: int, streaming: bool = False) -> tuple[list, list]:
    """Handle tool calls execution

    Returns:
        tuple: (tool_results, yield_items)
    """
    tool_results = []
    yield_items = []

    if streaming:
        yield_items.append({
            "type": "tool_calls_start",
            "tool_calls": [{"name": tc.name, "args": tc.args} for tc in tool_calls],
            "iteration": iteration
        })

    for tool_call in tool_calls:
        tool_result = await execute_tool_call(tool_call)
        tool_results.append(tool_result)

        if streaming:
            yield_items.append({
                "type": "tool_result",
                "tool_name": tool_call.name,
                "result": tool_result,
                "iteration": iteration
            })

    return tool_results, yield_items

def _create_tool_parts(tool_calls: list, tool_results: list) -> list:
    """Create tool parts for conversation history"""
    tool_parts = []
    for i, (tool_call, tool_result) in enumerate(zip(tool_calls, tool_results)):
        tool_parts.append(
            types.Part(
                function_call=tool_call
            )
        )
        tool_parts.append(
            types.Part(
                function_response=types.FunctionResponse(
                    name=tool_call.name,
                    response=tool_result
                )
            )
        )
    return tool_parts

def _create_client_and_config(json=False, tools=None, model=MODEL_GEMINI) -> tuple[genai.Client, types.GenerateContentConfig]:
    """Create Gemini client and configuration"""
    client = genai.Client(
        api_key=os.environ.get("GEMINI_API_KEY"),
    )

    config = types.GenerateContentConfig(
        temperature=0.7,
        top_p=0.95,
        top_k=64,
        max_output_tokens=8192,
        response_mime_type="application/json" if json else "text/plain",
        tools=tools,
    )

    return client, config

def _create_initial_contents(prompt: str) -> list:
    """Create initial conversation contents"""
    return [
        types.Content(
            role="user",
            parts=[types.Part.from_text(text=prompt)],
        ),
    ]

def _create_final_result(response_text: str, thinking_text: str, tool_calls: list, tool_results: list, iteration: int) -> dict:
    """Create final result dictionary"""
    result = {
        "type": "final",
        "content": response_text,
        "thinking": thinking_text,
        "iteration": iteration
    }

    if tool_calls:
        result["tool_calls"] = tool_calls
    if tool_results:
        result["tool_results"] = tool_results

    return result

async def _generate_iteration(client, model: str, contents: list, config: types.GenerateContentConfig,
                            iteration: int, streaming: bool = False) -> tuple[str, list, str, list, bool]:
    """Generate content for one iteration

    Returns:
        tuple: (response_text, tool_calls, thinking_text, yield_items, is_final)
    """
    response_text = ''
    tool_calls = []
    thinking_text = ''
    yield_items = []

    for chunk in client.models.generate_content_stream(
        model=model,
        contents=contents,
        config=config,
    ):
        chunk_text, chunk_tool_calls, chunk_thinking, chunk_yield_items = await _process_chunk(chunk, iteration, streaming)

        response_text += chunk_text
        tool_calls.extend(chunk_tool_calls)
        thinking_text += chunk_thinking
        yield_items.extend(chunk_yield_items)

    # If no tool calls, this is the final iteration
    is_final = len(tool_calls) == 0

    if not is_final:
        # Handle tool calls
        tool_results, tool_yield_items = await _handle_tool_calls(tool_calls, iteration, streaming)
        yield_items.extend(tool_yield_items)

        # Add tool call results to conversation history
        tool_parts = _create_tool_parts(tool_calls, tool_results)
        contents.append(
            types.Content(
                role="model",
                parts=tool_parts
            )
        )

        return response_text, tool_calls, thinking_text, yield_items, is_final, tool_results
    else:
        return response_text, tool_calls, thinking_text, yield_items, is_final, []

async def _generate_with_mode_streaming(prompt, json=False, tools=None, model=MODEL_GEMINI, max_iterations=5):
    """Core generation logic for streaming mode"""
    client, config = _create_client_and_config(json, tools, model)
    contents = _create_initial_contents(prompt)

    # Support multi-turn conversation and tool calling
    for iteration in range(max_iterations):
        response_text, tool_calls, thinking_text, yield_items, is_final, tool_results = await _generate_iteration(
            client, model, contents, config, iteration, streaming=True
        )

        # Yield all items from this iteration
        for item in yield_items:
            yield item

        # If this is the final iteration or no tool calls, return final result
        if is_final or iteration == max_iterations - 1:
            final_result = _create_final_result(response_text, thinking_text, tool_calls, tool_results, iteration)
            yield final_result
            return

async def _generate_with_mode_non_streaming(prompt, json=False, tools=None, model=MODEL_GEMINI, max_iterations=5):
    """Core generation logic for non-streaming mode"""
    client, config = _create_client_and_config(json, tools, model)
    contents = _create_initial_contents(prompt)

    # Support multi-turn conversation and tool calling
    for iteration in range(max_iterations):
        response_text, tool_calls, thinking_text, yield_items, is_final, tool_results = await _generate_iteration(
            client, model, contents, config, iteration, streaming=False
        )

        # If this is the final iteration or no tool calls, return final result
        if is_final or iteration == max_iterations - 1:
            return _create_final_result(response_text, thinking_text, tool_calls, tool_results, iteration)

    # Fallback return (should not reach here)
    return _create_final_result("", "", [], [], max_iterations - 1)

async def generate_stream(prompt, json=False, tools=None, model=MODEL_GEMINI, max_iterations=5) -> AsyncGenerator[Dict[str, Any], None]:
    """Generate content with streaming support and thinking output"""
    async for result in _generate_with_mode_streaming(prompt, json, tools, model, max_iterations):
        yield result

async def generate_with_thinking(prompt, json=False, tools=None, model=MODEL_GEMINI, max_iterations=5) -> Dict[str, Any]:
    """Generate content with thinking support (non-streaming)"""
    return await _generate_with_mode_non_streaming(prompt, json, tools, model, max_iterations)

async def generate(prompt, json=False, tools=None, model=MODEL_GEMINI, max_iterations=5):
    client = genai.Client(
        api_key=os.environ.get("GEMINI_API_KEY"),
    )

    contents = [
        types.Content(
            role="user",
            parts=[types.Part.from_text(text=prompt)],
        ),
    ]

    generate_content_config = types.GenerateContentConfig(
        temperature=0.7,
        top_p=0.95,
        top_k=64,
        max_output_tokens=8192,
        response_mime_type="application/json" if json else "text/plain",
        tools=tools,
    )

    # Support multi-turn conversation and tool calling
    for iteration in range(max_iterations):
        # Generate content
        response_text = ''
        tool_calls = []

        for chunk in client.models.generate_content_stream(
            model=model,
            contents=contents,
            config=generate_content_config,
        ):
            if chunk.text:
                response_text += chunk.text
            if chunk.candidates and chunk.candidates[0].content.parts:
                for part in chunk.candidates[0].content.parts:
                    if hasattr(part, 'function_call') and part.function_call:
                        tool_calls.append(part.function_call)

        # If no tool calls, return text response directly
        if not tool_calls:
            return response_text

        # Handle tool calls
        tool_results = []
        for tool_call in tool_calls:
            tool_result = await execute_tool_call(tool_call)
            tool_results.append(tool_result)

        # Add tool call results to conversation history
        tool_parts = []
        for i, (tool_call, tool_result) in enumerate(zip(tool_calls, tool_results)):
            tool_parts.append(
                types.Part(
                    function_call=tool_call
                )
            )
            tool_parts.append(
                types.Part(
                    function_response=types.FunctionResponse(
                        name=tool_call.name,
                        response=tool_result
                    )
                )
            )

        # Add assistant response and tool call results to conversation history
        contents.append(
            types.Content(
                role="model",
                parts=tool_parts
            )
        )

        # If this is the last iteration, return tool call results
        if iteration == max_iterations - 1:
            return {
                "text": response_text,
                "tool_calls": tool_calls,
                "tool_results": tool_results
            }

    return response_text

__all__ = [
    "generate",
    "generate_stream",
    "generate_with_thinking",
    "register_tool",
    "execute_tool_call",
    "TOOL_FUNCTIONS",
]
