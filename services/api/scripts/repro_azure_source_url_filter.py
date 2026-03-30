"""Reproduce the Azure content-filter issue on source-URL follow-up turns.

This script does two things in a single run:
1. Uses the project's current app logic to generate turn 1 and turn 2.
2. Replays turn 3 through a raw Azure chat-completions call with the same
   system prompt, history, and tool schema, without the app fallback.
3. Runs turn 3 again through the app path to show the current fallback result.

Expected outcome on the affected deployment:
- The raw Azure call raises a 400 `content_filter` / `ResponsibleAIPolicyViolation`
- The app-level call still returns the correct source URL because of the
  metadata fallback in `lib/iic_agent.py`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import traceback
import uuid

from pathlib import Path

import openai

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[3]
load_dotenv(ROOT / '.env', override=False)
load_dotenv(ROOT / 'services/api/.env', override=True)

API_ROOT = Path(__file__).resolve().parents[1]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from lib import clean, init
from lib.agent import (
    DEFAULT_SAMPLING,
    MODEL_LLM,
    _build_openai_tool_specs,
    get_client,
)
from lib.iic_agent import get_system_instruction, process_text_request


KNOWN_ARXIV_ID = 'arxiv:paper_id:2512.01863'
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


def _load_local_env() -> None:
    return None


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
    system_instruction: str,
    turn_1_text: str,
    turn_2_text: str,
) -> None:
    client = get_client()
    tool_specs, _ = _build_openai_tool_specs()
    messages = [
        {'role': 'system', 'content': system_instruction},
        {'role': 'user', 'content': TURN_1},
        {'role': 'assistant', 'content': turn_1_text},
        {'role': 'user', 'content': TURN_2},
        {'role': 'assistant', 'content': turn_2_text},
        {'role': 'user', 'content': TURN_3},
    ]

    print('=== RAW AZURE TURN 3 ===')
    print(json.dumps(messages[-3:], indent=2, ensure_ascii=False))
    print()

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
    _load_local_env()
    await init()
    parser = argparse.ArgumentParser()
    parser.add_argument(
        '--raw-only',
        action='store_true',
        help='Stop after the raw Azure reproduction and do not run app turn 3.',
    )
    args = parser.parse_args()

    session_id = str(uuid.uuid4())
    print(f'Session ID: {session_id}')
    print()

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

        await _run_raw_azure_turn_3(
            system_instruction,
            turn_1_text,
            turn_2_text,
        )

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
