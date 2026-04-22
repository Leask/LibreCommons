import asyncio
import os
import uuid

import pytest

import api.agent as agent
import lib.ai as shared_ai
from lib.arxiv import query_arxiv_tool
from lib.ai import register_tool
from api.agent import send


pytestmark = [pytest.mark.live_llm, pytest.mark.full_flow]


SKIP_REASON = (
    'API key not set'
    if not os.environ.get('AZURE_OPENAI_API_KEY')
    and not os.environ.get('OPENAI_API_KEY')
    else ''
)


def simple_calculator(a: int, b: int) -> int:
    """Adds two numbers."""
    return a + b


def _collect_chunks(**kwargs) -> str:
    async def _run() -> str:
        full_output = ''
        async for chunk in send(**kwargs):
            print(chunk, end='', flush=True)
            full_output += chunk
        return full_output

    return asyncio.run(_run())


@pytest.mark.skipif(bool(SKIP_REASON), reason=SKIP_REASON)
def test_real_send_with_arxiv():
    """Observe full user -> ai -> tools -> ai flow with real arXiv search."""
    register_tool(query_arxiv_tool)

    session_id = str(uuid.uuid4())
    message = "Search for recent papers about 'CUDA' on arXiv and summarize one."

    print(f'\n--- Starting Real Integration Test (Session: {session_id}) ---')
    shared_ai.DEBUG = True

    print('\n--- AI Output (Streaming) ---')
    full_output = _collect_chunks(
        session_id=session_id,
        message=message,
        yield_tools=True,
    )
    print('\n--- End of AI Output ---')

    assert len(full_output) > 20
    assert 'CUDA' in full_output.upper()


@pytest.mark.skipif(bool(SKIP_REASON), reason=SKIP_REASON)
def test_real_send_multi_tool():
    """Observe flow with multiple tools or consecutive calls matching real logic."""
    register_tool(simple_calculator)

    session_id = str(uuid.uuid4())
    message = 'What is 123 + 456? Use the simple_calculator tool.'

    print(f'\n--- Starting Real Calculator Test (Session: {session_id}) ---')
    shared_ai.DEBUG = True

    print('\n--- AI Output (Streaming) ---')
    full_output = _collect_chunks(
        session_id=session_id,
        message=message,
        yield_tools=True,
    )
    print('\n--- End of AI Output ---')

    assert '579' in full_output


@pytest.mark.skipif(bool(SKIP_REASON), reason=SKIP_REASON)
def test_real_send_grounding():
    """Observe flow with web grounding and compare with specialized tools."""
    session_id = str(uuid.uuid4())
    message = "Search for recent papers about 'CUDA' on arXiv and summarize one."

    print(f'\n--- Starting Real Grounding Comparison Test (Session: {session_id}) ---')
    shared_ai.DEBUG = True

    print('\n--- AI Output (Streaming) ---')
    full_output = _collect_chunks(
        session_id=session_id,
        message=message,
        yield_tools=True,
    )
    print('\n--- End of AI Output ---')

    assert len(full_output) > 20
    assert 'CUDA' in full_output.upper()
