"""Reproduce Azure source-URL follow-up behavior on the current branch.

This script:
1. Runs turn 1 and turn 2 through the current app path.
2. Replays turn 3 through a raw Azure chat-completions call using the same
   system prompt, history, and tool schema.
3. Runs turn 3 again through the app path for comparison.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import traceback
import uuid

from pathlib import Path

import openai

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / '.env', override=False)

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api.agent import get_system_instruction, process_text_request
from api.lifecycle import clean, init
from api.session import get_chat_history_async
from lib.ai import (
    DEFAULT_SAMPLING,
    MODEL_LLM,
    _build_openai_tool_specs,
    _convert_contents_to_messages,
    build_contents,
    get_client,
)


KNOWN_ARXIV_ID = 'arxiv:2512.01863'
TURN_1 = (
    f'For document {KNOWN_ARXIV_ID}, fetch metadata and reply using '
    'exactly two lines: TITLE=<title> and ID=<unified id>.'
)
TURN_2 = (
    'What unified ID did I ask about in this conversation? '
    'Reply with only that ID.'
)
TURN_3 = (
    f'For document {KNOWN_ARXIV_ID}, fetch metadata again and reply with '
    'only its source URL.'
)


def _extract_text(payload: list[dict]) -> str:
    if not payload:
        raise RuntimeError('Empty app payload.')
    first = payload[0]
    text = first.get('text')
    if not isinstance(text, str):
        raise RuntimeError(f'Unexpected payload: {payload}')
    return text


async def _run_app_turn(prompt: str, session_id: str) -> str:
    payload = await process_text_request(prompt, session_id=session_id)
    return _extract_text(payload)


async def _run_raw_azure_turn_3(
    session_id: str,
    system_instruction: str,
) -> None:
    history = await get_chat_history_async(session_id)
    contents = build_contents(history, TURN_3)
    messages = _convert_contents_to_messages(contents, system_instruction)
    tool_specs, _ = _build_openai_tool_specs()
    client = get_client()

    print('=== RAW AZURE TURN 3 ===')
    print(json.dumps(messages[-3:], indent=2, ensure_ascii=False))
    print()

    try:
        stream = await client.chat.completions.create(
            model=MODEL_LLM,
            messages=messages,
            tools=tool_specs or openai.NOT_GIVEN,
            tool_choice='auto' if tool_specs else openai.NOT_GIVEN,
            parallel_tool_calls=(
                True if tool_specs else openai.NOT_GIVEN
            ),
            stream=True,
            stream_options={'include_usage': True},
            **DEFAULT_SAMPLING,
        )
        chunks = []
        async for chunk in stream:
            chunks.append(chunk)
        print('Raw Azure turn 3 unexpectedly succeeded.')
        print(f'Chunk count: {len(chunks)}')
    except Exception as exc:
        print('Raw Azure turn 3 raised exception:')
        print(repr(exc))
        print()
        print(traceback.format_exc())


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        '--raw-only',
        action='store_true',
        help='Stop after the raw Azure reproduction.',
    )
    args = parser.parse_args()

    session_id = str(uuid.uuid4())
    print(f'Session ID: {session_id}')
    print()

    await init()
    try:
        system_instruction = await get_system_instruction()

        turn_1_text = await _run_app_turn(TURN_1, session_id)
        print('=== APP TURN 1 ===')
        print(turn_1_text)
        print()

        turn_2_text = await _run_app_turn(TURN_2, session_id)
        print('=== APP TURN 2 ===')
        print(turn_2_text)
        print()

        await _run_raw_azure_turn_3(session_id, system_instruction)

        if args.raw_only:
            print('Skipping app turn 3 because --raw-only was requested.')
            print()
            return 0

        turn_3_text = await _run_app_turn(TURN_3, session_id)
        print('=== APP TURN 3 ===')
        print(turn_3_text)
        print()
    finally:
        await clean()

    return 0


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
