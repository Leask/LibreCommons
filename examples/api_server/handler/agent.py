from google import genai
from google.genai import types
import os
import asyncio
import json
from typing import Dict, Any, Callable, AsyncGenerator

MODEL_GEMINI = "gemini-2.5-flash"
DEBUG_CHUNKS = os.environ.get("DEBUG_CHUNKS", "false").lower() == "true"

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

async def _process_chunk(chunk, iteration: int, streaming: bool = False, debug: bool = False) -> tuple[str, list, str, list]:
    """Process a single chunk from the LLM response

    Returns:
        tuple: (response_text, tool_calls, thinking_text, yield_items)
    """
    response_text = ''
    tool_calls = []
    thinking_text = ''
    yield_items = []

    # Debug mode to understand chunk structure
    if debug:
        _debug_chunk_structure(chunk, iteration)

    # Handle direct text content
    if chunk.text:
        response_text += chunk.text
        if streaming:
            yield_items.append({
                "type": "text",
                "content": chunk.text,
                "iteration": iteration
            })

    # Check for detailed content in candidates
    if hasattr(chunk, 'candidates') and chunk.candidates:
        for candidate in chunk.candidates:
            if hasattr(candidate, 'content') and candidate.content:
                if hasattr(candidate.content, 'parts') and candidate.content.parts:
                    for part in candidate.content.parts:
                        # Handle function calls first - don't process as text
                        if hasattr(part, 'function_call') and part.function_call:
                            tool_calls.append(part.function_call)
                        # Handle text parts (but skip if it's function call content)
                        elif hasattr(part, 'text') and part.text:
                            response_text += part.text
                            if streaming:
                                yield_items.append({
                                    "type": "text",
                                    "content": part.text,
                                    "iteration": iteration
                                })

                        # Handle thinking content (from thinkingConfig)
                        if hasattr(part, 'thinking') and part.thinking:
                            thinking_text += part.thinking
                            if streaming:
                                yield_items.append({
                                    "type": "thinking",
                                    "content": _format_thinking_content(part.thinking),
                                    "iteration": iteration
                                })

                        # Skip thought_signature and other non-text parts for thinking content
                        # Thinking content should only come from actual thinking parts
                else:
                    # Debug: candidate.content exists but parts is None or empty
                    if debug:
                        print(f"DEBUG: Candidate content exists but parts is None or empty: {type(candidate.content)}")

    return response_text, tool_calls, thinking_text, yield_items



def _format_thinking_content(thinking_text: str) -> str:
    """Format thinking content with proper <think> tags and line breaks"""
    if not thinking_text:
        return ""

    # Clean up the thinking text
    thinking_text = thinking_text.strip()

    # If it already has <think> tags, add line breaks around it
    if thinking_text.startswith('<think>') and thinking_text.endswith('</think>'):
        return f"\n{thinking_text}\n"

    # If it doesn't have tags, wrap it with line breaks
    if not thinking_text.startswith('<think>'):
        thinking_text = f"<think>{thinking_text}</think>\n"

    return thinking_text

def _debug_chunk_structure(chunk, iteration: int):
    """Debug function to understand chunk structure"""
    print(f"=== Chunk Debug (iteration {iteration}) ===")
    print(f"Chunk text: {chunk.text}")
    print(f"Chunk type: {type(chunk)}")

    if hasattr(chunk, 'candidates') and chunk.candidates:
        for i, candidate in enumerate(chunk.candidates):
            print(f"Candidate {i}: {type(candidate)}")
            if hasattr(candidate, 'content') and candidate.content:
                print(f"  Content type: {type(candidate.content)}")
                if hasattr(candidate.content, 'parts'):
                    for j, part in enumerate(candidate.content.parts):
                        print(f"    Part {j}: {type(part)}")
                        print(f"    Part attributes: {[attr for attr in dir(part) if not attr.startswith('_')]}")
                        if hasattr(part, 'text'):
                            print(f"    Part text: {part.text}")
                        # Skip thought_signature and data debugging as they're not relevant for thinking
    print("=== End Chunk Debug ===")

async def _handle_tool_calls(tool_calls: list, iteration: int, streaming: bool = False) -> tuple[list, list]:
    """Handle tool calls execution

    Returns:
        tuple: (tool_results, yield_items)
    """
    tool_results = []
    yield_items = []

    # In streaming mode, don't yield tool call events to user
    # Tool calls should be handled internally
    for tool_call in tool_calls:
        tool_result = await execute_tool_call(tool_call)
        tool_results.append(tool_result)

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
        "thinking": _format_thinking_content(thinking_text),
        "iteration": iteration
    }

    return result

async def _generate_iteration(client, model: str, contents: list, config: types.GenerateContentConfig,
                            iteration: int, streaming: bool = False, debug: bool = False) -> tuple[str, list, str, list, bool, list]:
    """Generate content for one iteration

    Returns:
        tuple: (response_text, tool_calls, thinking_text, yield_items, is_final, tool_results)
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
        chunk_text, chunk_tool_calls, chunk_thinking, chunk_yield_items = await _process_chunk(chunk, iteration, streaming, debug)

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
    """Core generation logic for streaming mode - tools are handled internally"""
    client, config = _create_client_and_config(json, tools, model)
    contents = _create_initial_contents(prompt)

    # Support multi-turn conversation and tool calling
    for iteration in range(max_iterations):
        # Generate content for this iteration (without streaming to user)
        response_text, tool_calls, thinking_text, yield_items, is_final, tool_results = await _generate_iteration(
            client, model, contents, config, iteration, streaming=False, debug=DEBUG_CHUNKS
        )

        # If this is the final iteration (no tool calls), stream the final result to user
        if is_final:
            # Stream the final content to user
            if response_text:
                yield {"type": "text", "content": response_text}
            if thinking_text:
                yield {"type": "thinking", "content": _format_thinking_content(thinking_text)}

            # Yield final result
            final_result = _create_final_result(response_text, thinking_text, tool_calls, tool_results, iteration)
            yield final_result
            return

        # If we have tool calls, execute them internally and continue to next iteration
        if tool_calls:
            # Tool calls are already executed in _generate_iteration
            # Continue to next iteration without yielding anything to user
            pass
        else:
            # No tool calls and not final - this shouldn't happen, but handle it
            if response_text:
                yield {"type": "text", "content": response_text}
            if thinking_text:
                yield {"type": "thinking", "content": _format_thinking_content(thinking_text)}

            final_result = _create_final_result(response_text, thinking_text, tool_calls, tool_results, iteration)
            yield final_result
            return

    # If we reach here, we've hit max_iterations
    final_result = _create_final_result("", "", [], [], max_iterations - 1)
    yield final_result

async def _generate_with_mode_non_streaming(prompt, json=False, tools=None, model=MODEL_GEMINI, max_iterations=5):
    """Core generation logic for non-streaming mode"""
    client, config = _create_client_and_config(json, tools, model)
    contents = _create_initial_contents(prompt)

    # Support multi-turn conversation and tool calling
    for iteration in range(max_iterations):
        response_text, tool_calls, thinking_text, yield_items, is_final, tool_results = await _generate_iteration(
            client, model, contents, config, iteration, streaming=False, debug=DEBUG_CHUNKS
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

async def generate(prompt, json=False, tools=None, model=MODEL_GEMINI, max_iterations=5):
    """Generate content with thinking support (non-streaming)"""
    return await _generate_with_mode_non_streaming(prompt, json, tools, model, max_iterations)

__all__ = [
    "generate",
    "generate_stream",
    "register_tool",
    "execute_tool_call",
    "TOOL_FUNCTIONS",
]
