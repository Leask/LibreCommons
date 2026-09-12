from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

import httpx

from a2a.client import ClientConfig, create_client
from a2a.helpers import get_stream_response_text, new_text_message
from a2a.types import Role, SendMessageConfiguration, SendMessageRequest


REPO_ROOT = Path(__file__).resolve().parent.parent

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

@pytest.fixture(scope="session")
def live_server():
    """Fixture to start and stop the server for the test session."""
    env = os.environ.copy()
    env['API_SERVER_PORT'] = '8081'

    command = [sys.executable, '-m', 'api']

    logger.info('Starting server with command: %s', ' '.join(command))
    server_process = subprocess.Popen(
        command,
        env=env,
        cwd=REPO_ROOT,
        preexec_fn=os.setsid,
    )

    time.sleep(10)

    if server_process.poll() is not None:
        pytest.fail('Server process terminated unexpectedly.')

    yield server_process

    logger.info('Tearing down server.')
    os.killpg(os.getpgid(server_process.pid), signal.SIGTERM)
    server_process.wait()

async def run_test_query(client, session_id, query_text):
    """Sends a query to the A2A server and returns the response."""
    message = new_text_message(
        query_text,
        context_id=session_id,
        role=Role.ROLE_USER,
    )
    request = SendMessageRequest(
        message=message,
        configuration=SendMessageConfiguration(
            accepted_output_modes=[
                'text/plain',
                'application/json',
                'text/markdown',
            ],
            return_immediately=False,
        ),
    )

    message_parts = []
    logger.info('Starting request for query %r...', query_text)
    async for chunk in client.send_message(request):
        text_content = get_stream_response_text(chunk)
        if text_content:
            message_parts.append(text_content)

    full_message = ''.join(message_parts)
    logger.info('Full response for %r: %s', query_text, full_message)
    return full_message

def test_unified_server_queries(live_server):
    """Tests the unified A2A server by sending both arXiv and PubMed queries."""
    del live_server

    async def async_test():
        base_url = os.getenv(
            'A2A_TEST_BASE_URL',
            'http://localhost:8081/api/a2a/',
        )
        token = os.getenv('A2A_TEST_BEARER_TOKEN')
        llm_api_key = (
            os.getenv('AZURE_OPENAI_API_KEY')
            or os.getenv('OPENAI_API_KEY')
        )

        timeout = httpx.Timeout(300.0)
        default_headers = {}
        if token:
            default_headers['Authorization'] = f'Bearer {token}'
        if llm_api_key:
            default_headers['AZURE_OPENAI_API_KEY'] = f'{llm_api_key}'

        async with httpx.AsyncClient(timeout=timeout, headers=default_headers) as httpx_client:
            try:
                client = await create_client(
                    base_url,
                    client_config=ClientConfig(
                        httpx_client=httpx_client,
                        streaming=True,
                        polling=False,
                        accepted_output_modes=[
                            'text/plain',
                            'application/json',
                            'text/markdown',
                        ],
                    ),
                )
                logger.info('Successfully created A2A client.')
            except Exception as e:
                pytest.fail(f'Failed to create A2A client: {e}')

            session_id = str(uuid4())

            # Test arXiv query
            arxiv_response = await run_test_query(
                client,
                session_id,
                'papers on CUDA',
            )
            assert len(arxiv_response) > 0
            assert 'CUDA' in arxiv_response or 'arXiv' in arxiv_response

            pubmed_response = await run_test_query(
                client,
                session_id,
                'papers related to healthcare',
            )
            assert len(pubmed_response) > 0
            assert 'healthcare' in pubmed_response or 'PubMed' in pubmed_response
            await client.close()
    
    asyncio.run(async_test())
