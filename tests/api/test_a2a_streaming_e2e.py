import asyncio
from uuid import uuid4

import httpx
import pytest
from a2a.client import ClientConfig, create_client
from a2a.helpers import get_stream_response_text, new_text_message
from a2a.types import (
    GetTaskRequest,
    Role,
    SendMessageConfiguration,
    SendMessageRequest,
    TaskState,
)
from a2a.utils.errors import TaskNotFoundError

from tests.api.policy_data import POLICY_TABLES, get_policy_sample
from tests.api.utils import llm_api_key


pytestmark = [pytest.mark.e2e, pytest.mark.full_flow]


@pytest.mark.parametrize('jurisdiction', list(POLICY_TABLES))
def test_a2a_streaming_text_query(api_server, jurisdiction):
    sample = get_policy_sample(jurisdiction)
    document_id = f"policy:{jurisdiction.lower()}:{sample['doc_id']}"
    display_id = f"Policy:{jurisdiction}:{sample['doc_id']}"
    title_hint = (sample.get('doc_title') or '').strip()
    title_probe = title_hint[:24] if title_hint else None

    async def _run() -> tuple[str, str]:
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
                task_ids: set[str] = set()
                async for chunk in client.send_message(request):
                    text_content = get_stream_response_text(chunk)
                    if text_content:
                        parts.append(text_content)
                    payload_name = chunk.WhichOneof('payload')
                    payload = getattr(chunk, payload_name)
                    task_id = getattr(payload, 'task_id', None)
                    if payload_name == 'task':
                        task_id = payload.id
                    if task_id:
                        task_ids.add(task_id)
                assert len(task_ids) == 1
                task_id = task_ids.pop()
                stored_task = await client.get_task(
                    GetTaskRequest(id=task_id),
                )
                assert stored_task.status.state == (
                    TaskState.TASK_STATE_COMPLETED
                )

                async with httpx.AsyncClient(
                    timeout=timeout,
                    headers={
                        'AZURE_OPENAI_API_KEY': f'other-owner-{uuid4()}',
                    },
                ) as other_httpx_client:
                    other_client = await create_client(
                        base_url,
                        client_config=ClientConfig(
                            httpx_client=other_httpx_client,
                            streaming=True,
                            polling=False,
                            accepted_output_modes=['text/plain'],
                        ),
                    )
                    try:
                        with pytest.raises(TaskNotFoundError):
                            await other_client.get_task(
                                GetTaskRequest(id=task_id),
                            )
                    finally:
                        await other_client.close()
                return ''.join(parts), task_id
            finally:
                await client.close()

    api_server.reset_log_cursor()
    text, task_id = asyncio.run(_run())
    text = text.strip()
    warnings = api_server.drain_warnings()
    assert not warnings, f"A2A server warnings/errors: {'; '.join(warnings)}"
    assert text
    assert task_id
    assert display_id in text
    if title_probe:
        assert title_probe.lower() in text.lower()
