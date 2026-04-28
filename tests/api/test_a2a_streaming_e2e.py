import asyncio
from uuid import uuid4

import httpx
import pytest
from a2a.client import ClientConfig, create_client
from a2a.helpers import get_stream_response_text, new_text_message
from a2a.types import Role, SendMessageConfiguration, SendMessageRequest

from tests.api.policy_ca_data import get_policy_ca_sample
from tests.api.utils import llm_api_key


pytestmark = [pytest.mark.e2e, pytest.mark.full_flow]


def test_a2a_streaming_text_query(api_server):
    sample = get_policy_ca_sample()
    document_id = f"policy:us-ca:{sample['doc_id']}"
    display_id = f"Policy:US-CA:{sample['doc_id']}"
    title_hint = (sample.get('doc_title') or '').strip()
    title_probe = title_hint[:24] if title_hint else None

    async def _run() -> str:
        headers = {
            'AZURE_OPENAI_API_KEY': llm_api_key(api_server),
        }
        base_url = f'http://127.0.0.1:{api_server.port}/api/a2a/'
        timeout = httpx.Timeout(180.0)

        async with httpx.AsyncClient(
            timeout=timeout,
            headers=headers,
        ) as httpx_client:
            client = await create_client(
                base_url,
                client_config=ClientConfig(
                    httpx_client=httpx_client,
                    streaming=True,
                    polling=False,
                    accepted_output_modes=['text/plain'],
                ),
            )
            try:
                request = SendMessageRequest(
                    message=new_text_message(
                        (
                            f'For document {document_id}, fetch metadata and '
                            'return its title and unified ID in one short '
                            'answer.'
                        ),
                        context_id=str(uuid4()),
                        role=Role.ROLE_USER,
                    ),
                    configuration=SendMessageConfiguration(
                        accepted_output_modes=['text/plain'],
                        return_immediately=False,
                    ),
                )

                parts = []
                async for chunk in client.send_message(request):
                    text_content = get_stream_response_text(chunk)
                    if text_content:
                        parts.append(text_content)
                return ''.join(parts)
            finally:
                await client.close()

    api_server.reset_log_cursor()
    text = asyncio.run(_run()).strip()
    warnings = api_server.drain_warnings()
    assert not warnings, f"A2A server warnings/errors: {'; '.join(warnings)}"
    assert text
    assert display_id in text
    if title_probe:
        assert title_probe.lower() in text.lower()
