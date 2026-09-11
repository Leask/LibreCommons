import asyncio
import re
from uuid import uuid4

import httpx
import pytest
from a2a.client import ClientConfig, create_client
from a2a.helpers import get_stream_response_text, new_text_message
from a2a.types import Role, SendMessageRequest
from google.protobuf.json_format import MessageToDict

from tests.api.utils import llm_api_key


pytestmark = [pytest.mark.e2e, pytest.mark.llm, pytest.mark.full_flow]


def completed_tools(value):
    if isinstance(value, dict):
        if value.get('tool') and value.get('status') == 'completed':
            yield value
        for child in value.values():
            yield from completed_tools(child)
    elif isinstance(value, list):
        for child in value:
            yield from completed_tools(child)


@pytest.mark.parametrize(
    ('code', 'topic'),
    [
        ('SG', 'personal data protection obligations'),
        ('KZ', 'AIFC financial services rules'),
        ('EU', 'European Commission regulation'),
    ],
)
def test_policy_search_then_document_analysis(api_server, code, topic):
    async def exercise():
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(240),
            headers={'AZURE_OPENAI_API_KEY': llm_api_key(api_server)},
        ) as http:
            client = await create_client(
                f'http://127.0.0.1:{api_server.port}/api/a2a/',
                client_config=ClientConfig(
                    httpx_client=http,
                    streaming=True,
                    polling=False,
                    accepted_output_modes=['text/plain'],
                ),
            )
            context = str(uuid4())

            async def ask(text):
                request = SendMessageRequest(
                    message=new_text_message(
                        text,
                        context_id=context,
                        role=Role.ROLE_USER,
                    )
                )
                parts = []
                calls = []
                async for event in client.send_message(request):
                    calls.extend(completed_tools(MessageToDict(event)))
                    value = get_stream_response_text(event)
                    if value:
                        parts.append(value)
                return ''.join(parts), calls

            try:
                answer, search_calls = await ask(
                    f'Use query_policy_tool to search the {code} corpus for '
                    f'{topic}. Set jurisdictions to ["{code}"], return at most '
                    'two documents, and do not use web search. Give one title '
                    'and its exact unified ID. Keep the answer short.'
                )
                searches = [
                    call for call in search_calls if call['tool'] == 'query_policy_tool'
                ]
                assert searches, search_calls
                assert all(
                    call['input']['jurisdictions'] == [code] for call in searches
                )
                assert all(
                    isinstance(call['input']['topic'], list) for call in searches
                )
                match = re.search(
                    rf'Policy:{re.escape(code)}:[0-9a-fA-F-]{{36}}',
                    answer,
                )
                assert match, answer
                identifier = match.group(0)
                followup, document_calls = await ask(
                    f'For {identifier}, get its metadata and search its '
                    f'in-document chunks about {topic}. Summarize one finding '
                    'in two sentences and cite the same unified ID. Do not '
                    'assume that historical documents are current law.'
                )
                for required, id_parameter in (
                    ('get_meta_by_id', 'identifier'),
                    ('query_chunks_in_document', 'document_id'),
                ):
                    assert any(
                        call['tool'] == required
                        and call['input'][id_parameter].lower() == identifier.lower()
                        for call in document_calls
                    ), document_calls
                assert identifier in followup, followup
                assert len(followup.strip()) > len(identifier)
            finally:
                await client.close()

    asyncio.run(exercise())
