from __future__ import annotations
import logging
import os
import time
import pytest
import subprocess
import signal
from http.cookiejar import MozillaCookieJar
from pathlib import Path
import asyncio

import httpx

from a2a.client import A2ACardResolver, ClientFactory
from a2a.client.client import ClientConfig
from a2a.types import (
    AgentCard,
    Message,
    MessageSendConfiguration,
    MessageSendParams,
    TaskStatusUpdateEvent,
)
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from uuid import uuid4

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

@pytest.fixture(scope="session")
def live_server():
    """Fixture to start and stop the server for the test session."""
    env = os.environ.copy()
    env["API_SERVER_PORT"] = "8080"
    env["API_A2A_SERVER_PORT"] = "8082"
    
    command = [".venv/bin/python3", "__main__.py"]
    
    logger.info(f"Starting server with command: {' '.join(command)}")
    server_process = subprocess.Popen(
        command, 
        env=env,
        preexec_fn=os.setsid  # Create a new process group
    )
    
    # Wait for the server to initialize
    time.sleep(10)
    
    # Check if the process started correctly
    if server_process.poll() is not None:
        pytest.fail("Server process terminated unexpectedly.")

    yield server_process
    
    logger.info("Tearing down server.")
    # Terminate the entire process group
    os.killpg(os.getpgid(server_process.pid), signal.SIGTERM)
    server_process.wait()

def extract_text_from_message(chunk: Message) -> str:
    """Extract text content from a Message object."""
    text_content = ""
    if hasattr(chunk, 'parts') and chunk.parts:
        for part in chunk.parts:
            if hasattr(part, 'text') and part.text:
                text_content += part.text
            elif hasattr(part, 'root') and hasattr(part.root, 'text'):
                text_content += part.root.text
    elif hasattr(chunk, 'content'):
        text_content = chunk.content
    elif hasattr(chunk, 'text'):
        text_content = chunk.text
    return text_content

async def run_test_query(client, session_id, query_text):
    """Sends a query to the A2A server and returns the response."""
    message = Message(
        role='user',
        parts=[{'kind': 'text', 'text': query_text}],
        message_id=str(uuid4()),
        context_id=session_id,
    )

    server_supports_streaming = (await client.get_card()).capabilities.streaming
    mode_text = "streaming" if server_supports_streaming else "non-streaming"
    logger.info(f"🚀 Starting {mode_text} request for query: '{query_text}'...")
    
    message_parts = []
    if server_supports_streaming:
        config = MessageSendConfiguration(
            accepted_output_modes=client._config.accepted_output_modes,
            blocking=False,
        )
        params = MessageSendParams(message=message, configuration=config)
        stream_generator = client._transport.send_message_streaming(params, context=None)
        async for chunk in stream_generator:
            if isinstance(chunk, Message):
                text_content = extract_text_from_message(chunk)
                if text_content:
                    message_parts.append(text_content)
            elif isinstance(chunk, TaskStatusUpdateEvent):
                if chunk.status and chunk.status.message:
                    text_content = extract_text_from_message(chunk.status.message)
                    if text_content:
                        message_parts.append(text_content)
    else:
        async for chunk in client.send_message(message):
            if isinstance(chunk, Message):
                text_content = extract_text_from_message(chunk)
                if text_content:
                    message_parts.append(text_content)
            elif isinstance(chunk, TaskStatusUpdateEvent):
                if chunk.status and chunk.status.message:
                    text_content = extract_text_from_message(chunk.status.message)
                    if text_content:
                        message_parts.append(text_content)

    full_message = "".join(message_parts)
    logger.info(f"✅ Full response for '{query_text}': {full_message}")
    return full_message

def test_unified_server_queries(live_server):
    """Tests the unified A2A server by sending both arXiv and PubMed queries."""
    async def async_test():
        base_url = os.getenv('A2A_TEST_BASE_URL', 'http://localhost:8082/')
        token = os.getenv('A2A_TEST_BEARER_TOKEN')
        gemini_api_key = os.getenv('GEMINI_API_KEY')

        timeout = httpx.Timeout(300.0)
        default_headers = {}
        if token:
            default_headers['Authorization'] = f'Bearer {token}'
        if gemini_api_key:
            default_headers['GEMINI_API_KEY'] = f'{gemini_api_key}'

        async with httpx.AsyncClient(timeout=timeout, headers=default_headers) as httpx_client:
            resolver = A2ACardResolver(httpx_client=httpx_client, base_url=base_url)
            
            try:
                agent_card = await resolver.get_agent_card()
                logger.info("Successfully fetched agent card.")
            except Exception as e:
                pytest.fail(f"Failed to fetch agent card: {e}")

            client_config = ClientConfig(
                httpx_client=httpx_client,
                streaming=agent_card.capabilities.streaming,
                polling=not agent_card.capabilities.streaming,
                accepted_output_modes=['text/plain', 'application/json', 'text/markdown']
            )
            factory = ClientFactory(client_config)
            client = factory.create(agent_card)
            
            session_id = str(uuid4())
            
            # Test arXiv query
            arxiv_response = await run_test_query(client, session_id, "papers on CUDA")
            assert len(arxiv_response) > 0
            assert "CUDA" in arxiv_response or "arXiv" in arxiv_response

            # Test PubMed query
            pubmed_response = await run_test_query(client, session_id, "papers related to healthcare")
            assert len(pubmed_response) > 0
            assert "healthcare" in pubmed_response or "PubMed" in pubmed_response
    
    asyncio.run(async_test())
