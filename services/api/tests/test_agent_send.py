
import pytest
import uuid
import os
from lib.agent import send, register_tool
from lib._arxiv import query_arxiv_tool

# Real tool for testing
def simple_calculator(a: int, b: int):
    """Adds two numbers."""
    return a + b

@pytest.mark.skipif(not os.environ.get("GEMINI_API_KEY") and not os.environ.get("GOOGLE_API_KEY"), reason="API key not set")
def test_real_send_with_arxiv():
    """Observe full user -> ai -> tools -> ai flow with real arXiv search."""
    register_tool(query_arxiv_tool)

    session_id = str(uuid.uuid4())
    message = "Search for recent papers about 'CUDA' on arXiv and summarize one."

    print(f"\n--- Starting Real Integration Test (Session: {session_id}) ---")

    # Run with DEBUG=True to see the internal turn logging and tool visualization
    import lib.agent
    lib.agent.DEBUG = True

    print("\n--- AI Output (Streaming) ---")
    full_output = ""
    for chunk in send(session_id=session_id, message=message, yield_tools=True):
        print(chunk, end="", flush=True)
        full_output += chunk
    print("\n--- End of AI Output ---")

    # Basic assertions to ensure we got SOME response
    assert len(full_output) > 20
    assert "CUDA" in full_output.upper()

@pytest.mark.skipif(not os.environ.get("GEMINI_API_KEY") and not os.environ.get("GOOGLE_API_KEY"), reason="API key not set")
def test_real_send_multi_tool():
    """Observe flow with multiple tools or consecutive calls matching real logic."""
    register_tool(simple_calculator)

    session_id = str(uuid.uuid4())
    message = "What is 123 + 456? Use the simple_calculator tool."

    print(f"\n--- Starting Real Calculator Test (Session: {session_id}) ---")

    import lib.agent
    lib.agent.DEBUG = True

    print("\n--- AI Output (Streaming) ---")
    full_output = ""
    for chunk in send(session_id=session_id, message=message, yield_tools=True):
        print(chunk, end="", flush=True)
        full_output += chunk
    print("\n--- End of AI Output ---")

    assert "579" in full_output

@pytest.mark.skipif(not os.environ.get("GEMINI_API_KEY") and not os.environ.get("GOOGLE_API_KEY"), reason="API key not set")
def test_real_send_grounding():
    """Observe flow with Google Search grounding and compare with specialized tools."""
    session_id = str(uuid.uuid4())
    # Align prompt with ArXiv test to compare how Google Search handles it
    message = "Search for recent papers about 'CUDA' on arXiv and summarize one."

    print(f"\n--- Starting Real Grounding Comparison Test (Session: {session_id}) ---")

    import lib.agent
    lib.agent.DEBUG = True

    print("\n--- AI Output (Streaming) ---")
    full_output = ""
    for chunk in send(session_id=session_id, message=message, yield_tools=True):
        print(chunk, end="", flush=True)
        full_output += chunk
    print("\n--- End of AI Output ---")

    # Lowered assertion for comparison: ensure we got a summary
    assert len(full_output) > 20
    assert "CUDA" in full_output.upper()
