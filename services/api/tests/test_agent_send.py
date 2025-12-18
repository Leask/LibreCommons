
import pytest
from unittest.mock import MagicMock, patch
from google.genai import types
from lib.agent import send, register_tool

# Mock helper classes
class MockPart:
    def __init__(self, text=None, thought=False, function_call=None):
        self.text = text
        self.thought = thought
        self.function_call = function_call

class MockContent:
    def __init__(self, parts):
        self.parts = parts

class MockCandidate:
    def __init__(self, content):
        self.content = content

class MockChunk:
    def __init__(self, candidates=None, usage_metadata=None):
        self.candidates = candidates
        self.usage_metadata = usage_metadata

class MockFunctionCall:
    def __init__(self, name, args, id="call_id_1"):
        self.name = name
        self.args = args
        self.id = id

class MockUsage:
    def __init__(self, prompt_tokens=0, candidates_tokens=0, total_tokens=0):
        self.prompt_token_count = prompt_tokens
        self.candidates_token_count = candidates_tokens
        self.total_token_count = total_tokens

# Mock tool
def dummy_tool(arg1: str):
    return f"Processed {arg1}"

@pytest.fixture
def mock_genai_client():
    with patch("lib.agent.get_client") as mock:
        client = MagicMock()
        mock.return_value = client
        yield client

@pytest.fixture
def mock_session_db():
    with patch("lib.agent.get_or_create_session") as mock_sess, \
         patch("lib.agent.get_chat_history") as mock_hist, \
         patch("lib.agent.add_chat_history") as mock_add:

        mock_sess.return_value = MagicMock()
        mock_hist.return_value = []
        yield mock_sess, mock_hist, mock_add

def test_send_text_only(mock_genai_client, mock_session_db):
    # Setup mock response for text
    mock_chunk = MockChunk(
        candidates=[MockCandidate(MockContent([MockPart(text="Hello world")]))],
        usage_metadata=MockUsage(10, 10, 20)
    )
    mock_genai_client.models.generate_content_stream.return_value = [mock_chunk]

    # Run
    response_chunks = list(send(session_id="test-session", message="Hi"))

    # Verify
    assert "Hello world" in "".join(response_chunks)
    mock_genai_client.models.generate_content_stream.assert_called_once()


def test_send_tool_execution(mock_genai_client, mock_session_db):
    # Register dummy tool
    register_tool(dummy_tool)

    # 1. First response: Function Call
    fc_chunk = MockChunk(
        candidates=[MockCandidate(MockContent([
            MockPart(function_call=MockFunctionCall("dummy_tool", {"arg1": "test"}))
        ]))]
    )

    # 2. Second response: Text result after tool
    text_chunk = MockChunk(
        candidates=[MockCandidate(MockContent([MockPart(text="Tool done")]))],
        usage_metadata=MockUsage(20, 10, 30)
    )

    # Configure side_effect for generate_content_stream
    # Call 1 returns [fc_chunk], Call 2 returns [text_chunk]
    mock_genai_client.models.generate_content_stream.side_effect = [[fc_chunk], [text_chunk]]

    # Run with yield_tools=True to see tool output
    chunks = list(send(session_id="test-session", message="Run tool", yield_tools=True))
    full_output = "".join(chunks)

    # Verify tool visualization was yielded
    assert "ƒ dummy_tool" in full_output
    assert "- arg1: test" in full_output

    # Verify final text response
    assert "Tool done" in full_output

    # Verify client was called twice
    assert mock_genai_client.models.generate_content_stream.call_count == 2

    # Verify 2nd call included FunctionResponse
    second_call_args = mock_genai_client.models.generate_content_stream.call_args_list[1]
    _, kwargs = second_call_args
    contents = kwargs['contents']

    # Expected:
    # 0: User message "Run tool"
    # 1: Model response (FunctionCall)
    # 2: User response (FunctionResponse)
    assert len(contents) == 3
    assert contents[1].role == "model"
    assert contents[1].parts[0].function_call.name == "dummy_tool"

    assert contents[2].role == "user"
    # Check if FunctionResponse part is correct
    # Note: Mocking Part.from_function_response might be needed if it's not a simple struct in real code,
    # but existing `agent.py` calls types.Part.from_function_response.
    # We rely on the real `google.genai.types` being imported in `agent.py`.
    # Since we didn't mock `types` inside `agent.py`, it uses real types.
    # This might fail if types is not available in environment.
    # For this test, we assume `services.api.lib.agent` imports `types`.
