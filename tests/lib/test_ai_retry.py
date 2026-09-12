import asyncio
import json
import subprocess
import sys
import time
from types import SimpleNamespace

import httpx

import lib.llm as shared_llm


def _usage(
    prompt_tokens: int = 1,
    completion_tokens: int = 1,
    total_tokens: int = 2,
):
    return SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
    )


def _completed_response(output, *, response_id='resp_1', output_text=''):
    return SimpleNamespace(
        id=response_id,
        output=output,
        output_text=output_text,
        usage=_usage(),
    )


class _FakeResponsesGenerate:
    def __init__(self):
        self.calls = 0

    async def create(self, **kwargs):
        del kwargs
        self.calls += 1
        if self.calls == 1:
            raise httpx.ReadTimeout('temporary overload')
        return SimpleNamespace(
            output_text='ok',
            usage=_usage(),
        )


class _FakeResponsesStream:
    def __init__(self):
        self.calls = 0

    async def create(self, **kwargs):
        del kwargs
        self.calls += 1
        if self.calls == 1:
            async def failing_stream():
                for item in ():
                    yield item
                raise httpx.ReadTimeout('temporary overload')

            return failing_stream()

        async def success_stream():
            yield SimpleNamespace(
                type='response.output_text.delta',
                delta='hello\n',
            )
            yield SimpleNamespace(
                type='response.completed',
                response=_completed_response(
                    [SimpleNamespace(type='message')],
                    output_text='hello\n',
                ),
            )

        return success_stream()


def test_generate_retries_retryable_model_errors(monkeypatch):
    fake_responses = _FakeResponsesGenerate()
    fake_client = SimpleNamespace(responses=fake_responses)
    retry_calls = []

    async def fake_sleep_before_retry(label, attempt, exc):
        retry_calls.append((label, attempt, str(exc)))

    monkeypatch.setattr(
        shared_llm,
        'get_client',
        lambda llm_api_key=None: fake_client,
    )
    monkeypatch.setattr(shared_llm, '_sleep_before_retry', fake_sleep_before_retry)
    monkeypatch.setattr(shared_llm, 'MODEL_MAX_RETRY_ATTEMPTS', 2)

    result = asyncio.run(shared_llm.generate('test prompt'))

    assert result == 'ok'
    assert fake_responses.calls == 2
    assert len(retry_calls) == 1
    assert retry_calls[0][0] == 'generate'


def test_refine_query_uses_fast_deployment(monkeypatch):
    captured_kwargs = {}

    class _FakeResponses:
        async def create(self, **kwargs):
            captured_kwargs.update(kwargs)
            return SimpleNamespace(
                output_text=json.dumps(
                    {
                        'topics': ['test sentence', 'test keyword'],
                    }
                ),
                usage=_usage(),
            )

    fake_client = SimpleNamespace(responses=_FakeResponses())

    monkeypatch.setattr(
        shared_llm,
        'get_client',
        lambda llm_api_key=None: fake_client,
    )

    result = asyncio.run(shared_llm.refine_query('test topic'))

    assert result == ['test sentence', 'test keyword']
    assert (
        captured_kwargs['model']
        == shared_llm.AZURE_OPENAI_DEPLOYMENT_FAST
    )


def test_refine_query_falls_back_without_retry(monkeypatch):
    class _FailingResponses:
        def __init__(self):
            self.calls = 0

        async def create(self, **kwargs):
            del kwargs
            self.calls += 1
            raise httpx.ReadTimeout('refine timeout')

    fake_responses = _FailingResponses()
    fake_client = SimpleNamespace(responses=fake_responses)

    monkeypatch.setattr(
        shared_llm,
        'get_client',
        lambda llm_api_key=None: fake_client,
    )

    result = asyncio.run(shared_llm.refine_query('test topic'))

    assert result == ['test topic']
    assert fake_responses.calls == 1


def test_openai_deployment_defaults_ignore_empty_env():
    script = (
        'import json, lib.llm as llm; '
        'print(json.dumps({'
        '"api_version": llm.AZURE_OPENAI_API_VERSION, '
        '"deployment": llm.AZURE_OPENAI_DEPLOYMENT, '
        '"fast": llm.AZURE_OPENAI_DEPLOYMENT_FAST'
        '}))'
    )
    env = {
        'AZURE_OPENAI_API_VERSION': '',
        'AZURE_OPENAI_DEPLOYMENT': '',
        'AZURE_OPENAI_DEPLOYMENT_FAST': '',
        'MODEL_LLM': '',
    }
    completed = subprocess.run(
        [sys.executable, '-c', script],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    defaults = json.loads(completed.stdout)

    assert defaults == {
        'api_version': '2025-04-01-preview',
        'deployment': 'gpt-5.4',
        'fast': 'gpt-5.4-mini',
    }


def test_send_retries_stream_errors_before_output(monkeypatch):
    fake_responses = _FakeResponsesStream()
    fake_client = SimpleNamespace(responses=fake_responses)
    retry_calls = []

    async def fake_sleep_before_retry(label, attempt, exc):
        retry_calls.append((label, attempt, str(exc)))

    async def collect_output():
        chunks = []
        contents = [{'role': 'user', 'content': 'hello world'}]
        async for chunk in shared_llm.stream_chat_response(contents):
            chunks.append(chunk)
        return ''.join(chunks)

    monkeypatch.setattr(
        shared_llm,
        'get_client',
        lambda llm_api_key=None: fake_client,
    )
    monkeypatch.setattr(shared_llm, '_sleep_before_retry', fake_sleep_before_retry)
    monkeypatch.setattr(shared_llm, 'MODEL_MAX_RETRY_ATTEMPTS', 2)

    result = asyncio.run(collect_output())

    assert result == 'hello\n'
    assert fake_responses.calls == 2
    assert len(retry_calls) == 1
    assert retry_calls[0][0] == 'send'


def test_send_executes_function_calls_in_parallel(monkeypatch):
    class _FakeResponses:
        def __init__(self):
            self.calls = 0
            self.request_kwargs = []

        async def create(self, **kwargs):
            self.request_kwargs.append(kwargs)
            self.calls += 1

            if self.calls == 1:
                async def tool_stream():
                    yield SimpleNamespace(
                        type='response.completed',
                        response=_completed_response(
                            [
                                SimpleNamespace(
                                    type='function_call',
                                    call_id='call_0',
                                    name='slow_tool',
                                    arguments=json.dumps({'delay': 0.2}),
                                ),
                                SimpleNamespace(
                                    type='function_call',
                                    call_id='call_1',
                                    name='slow_tool',
                                    arguments=json.dumps({'delay': 0.2}),
                                ),
                            ],
                            response_id='resp_tools',
                        ),
                    )

                return tool_stream()

            async def final_stream():
                yield SimpleNamespace(
                    type='response.output_text.delta',
                    delta='done\n',
                )
                yield SimpleNamespace(
                    type='response.completed',
                    response=_completed_response(
                        [SimpleNamespace(type='message')],
                        response_id='resp_done',
                        output_text='done\n',
                    ),
                )

            return final_stream()

    async def slow_tool(delay: float) -> str:
        await asyncio.sleep(delay)
        return f'slept {delay}'

    fake_client = SimpleNamespace(responses=_FakeResponses())
    original_tools = list(shared_llm.tools)

    async def collect_output():
        chunks = []
        contents = [
            {'role': 'user', 'content': 'previous question'},
            {'role': 'assistant', 'content': 'previous answer'},
            {'role': 'user', 'content': 'hello world'},
        ]
        async for chunk in shared_llm.stream_chat_response(
            contents,
            system_instruction='system rules',
        ):
            chunks.append(chunk)
        return ''.join(chunks)

    monkeypatch.setattr(
        shared_llm,
        'get_client',
        lambda llm_api_key=None: fake_client,
    )

    try:
        shared_llm.tools[:] = []
        shared_llm.register_tool(slow_tool)

        started = time.perf_counter()
        result = asyncio.run(collect_output())
        elapsed = time.perf_counter() - started
    finally:
        shared_llm.tools[:] = original_tools

    assert result == 'done\n'
    assert elapsed < 0.35
    assert [
        call.get('instructions')
        for call in fake_client.responses.request_kwargs
    ] == ['system rules', 'system rules']

    first_request, tool_result_request = fake_client.responses.request_kwargs
    assert first_request['previous_response_id'] is shared_llm.openai.NOT_GIVEN
    assert [
        item['role']
        for item in first_request['input']
    ] == ['user', 'assistant', 'user']
    assert [
        item['content']
        for item in first_request['input']
    ] == ['previous question', 'previous answer', 'hello world']
    assert (
        tool_result_request['previous_response_id']
        is shared_llm.openai.NOT_GIVEN
    )
    assert [
        item['role']
        for item in tool_result_request['input'][:3]
    ] == ['user', 'assistant', 'user']
    assert [
        item['content']
        for item in tool_result_request['input'][:3]
    ] == ['previous question', 'previous answer', 'hello world']
    assert tool_result_request['input'][3:] == [
        {
            'type': 'function_call',
            'call_id': 'call_0',
            'name': 'slow_tool',
            'arguments': json.dumps({'delay': 0.2}),
        },
        {
            'type': 'function_call',
            'call_id': 'call_1',
            'name': 'slow_tool',
            'arguments': json.dumps({'delay': 0.2}),
        },
        {
            'type': 'function_call_output',
            'call_id': 'call_0',
            'output': 'slept 0.2',
        },
        {
            'type': 'function_call_output',
            'call_id': 'call_1',
            'output': 'slept 0.2',
        },
    ]


def test_stream_chat_response_accepts_dict_function_call_events(monkeypatch):
    class _FakeResponses:
        def __init__(self):
            self.calls = 0
            self.request_kwargs = []

        async def create(self, **kwargs):
            self.request_kwargs.append(kwargs)
            self.calls += 1

            if self.calls == 1:
                async def tool_stream():
                    yield SimpleNamespace(
                        type='response.completed',
                        response=_completed_response(
                            [{
                                'type': 'function_call',
                                'call_id': 'call_dict',
                                'name': 'dict_tool',
                                'arguments': json.dumps({'value': 'ok'}),
                            }],
                            response_id='resp_tools',
                        ),
                    )

                return tool_stream()

            async def final_stream():
                yield SimpleNamespace(
                    type='response.output_text.delta',
                    delta='done\n',
                )
                yield SimpleNamespace(
                    type='response.completed',
                    response=_completed_response(
                        [SimpleNamespace(type='message')],
                        response_id='resp_done',
                        output_text='done\n',
                    ),
                )

            return final_stream()

    def dict_tool(value: str) -> str:
        return f'value={value}'

    fake_client = SimpleNamespace(responses=_FakeResponses())
    original_tools = list(shared_llm.tools)

    async def collect_output():
        chunks = []
        contents = [{'role': 'user', 'content': 'hello world'}]
        async for chunk in shared_llm.stream_chat_response(contents):
            chunks.append(chunk)
        return ''.join(chunks)

    monkeypatch.setattr(
        shared_llm,
        'get_client',
        lambda llm_api_key=None: fake_client,
    )

    try:
        shared_llm.tools[:] = []
        shared_llm.register_tool(dict_tool)
        result = asyncio.run(collect_output())
    finally:
        shared_llm.tools[:] = original_tools

    assert result == 'done\n'
    assert fake_client.responses.request_kwargs[1]['input'][1:] == [
        {
            'type': 'function_call',
            'call_id': 'call_dict',
            'name': 'dict_tool',
            'arguments': json.dumps({'value': 'ok'}),
        },
        {
            'type': 'function_call_output',
            'call_id': 'call_dict',
            'output': 'value=ok',
        },
    ]


def test_stream_chat_response_yields_tool_progress_events(monkeypatch):
    class _FakeResponses:
        def __init__(self):
            self.calls = 0

        async def create(self, **kwargs):
            del kwargs
            self.calls += 1

            if self.calls == 1:
                async def tool_stream():
                    yield SimpleNamespace(
                        type='response.completed',
                        response=_completed_response(
                            [
                                SimpleNamespace(
                                    type='function_call',
                                    call_id='call_0',
                                    name='query_pubmed_tool',
                                    arguments=json.dumps(
                                        {'topic': ['microglia']}
                                    ),
                                ),
                            ],
                            response_id='resp_tools',
                        ),
                    )

                return tool_stream()

            async def final_stream():
                yield SimpleNamespace(
                    type='response.output_text.delta',
                    delta='done\n',
                )
                yield SimpleNamespace(
                    type='response.completed',
                    response=_completed_response(
                        [SimpleNamespace(type='message')],
                        response_id='resp_done',
                        output_text='done\n',
                    ),
                )

            return final_stream()

    async def query_pubmed_tool(topic):
        del topic
        return [{'id': 'PMID:123', 'title': 'Example'}]

    fake_client = SimpleNamespace(responses=_FakeResponses())
    original_tools = list(shared_llm.tools)

    async def collect_output():
        chunks = []
        contents = [{'role': 'user', 'content': 'find pubmed papers'}]
        async for chunk in shared_llm.stream_chat_response(
            contents,
            yield_progress_events=True,
        ):
            chunks.append(chunk)
        return chunks

    monkeypatch.setattr(
        shared_llm,
        'get_client',
        lambda llm_api_key=None: fake_client,
    )

    try:
        shared_llm.tools[:] = []
        shared_llm.register_tool(query_pubmed_tool)
        chunks = asyncio.run(collect_output())
    finally:
        shared_llm.tools[:] = original_tools

    progress = [
        chunk.text
        for chunk in chunks
        if isinstance(chunk, shared_llm.ChatProgressEvent)
    ]
    text = ''.join(chunk for chunk in chunks if isinstance(chunk, str))

    assert progress == [
        'Reasoning about the request.',
        'Finished reasoning.',
        'Running PubMed search via query_pubmed_tool. '
        'args={"topic": ["microglia"]}',
        'Finished PubMed search via query_pubmed_tool. '
        'args={"topic": ["microglia"]}',
        'Reasoning about the request.',
        'Finished reasoning.',
    ]
    assert text == 'done\n'


def test_stream_chat_response_yields_reasoning_progress_events(monkeypatch):
    class _FakeResponses:
        async def create(self, **kwargs):
            del kwargs

            async def final_stream():
                yield SimpleNamespace(
                    type='response.reasoning_summary_text.delta',
                    delta='I will answer directly.',
                )
                yield SimpleNamespace(
                    type='response.reasoning_summary_text.done',
                )
                yield SimpleNamespace(
                    type='response.output_text.delta',
                    delta='done\n',
                )
                yield SimpleNamespace(
                    type='response.completed',
                    response=_completed_response(
                        [SimpleNamespace(type='message')],
                        response_id='resp_done',
                        output_text='done\n',
                    ),
                )

            return final_stream()

    fake_client = SimpleNamespace(responses=_FakeResponses())

    async def collect_output():
        chunks = []
        contents = [{'role': 'user', 'content': 'answer directly'}]
        async for chunk in shared_llm.stream_chat_response(
            contents,
            yield_thinking=True,
            yield_progress_events=True,
        ):
            chunks.append(chunk)
        return chunks

    monkeypatch.setattr(
        shared_llm,
        'get_client',
        lambda llm_api_key=None: fake_client,
    )

    chunks = asyncio.run(collect_output())
    progress = [
        chunk.text
        for chunk in chunks
        if isinstance(chunk, shared_llm.ChatProgressEvent)
    ]
    text = ''.join(chunk for chunk in chunks if isinstance(chunk, str))

    assert progress == [
        'Reasoning about the request.',
        'Reasoning: I will answer directly.',
        'Finished reasoning.',
    ]
    assert text == 'done\n'


def test_serialize_tool_result_compacts_search_documents():
    documents = [
        {
            'id': 'arXiv:1234.56789',
            'title': 'Test title',
            'abstract': 'a' * 3000,
            'introduction': 'b' * 3000,
            'authors': [f'Author {i}' for i in range(12)],
            'organizations': [f'Org {i}' for i in range(12)],
            'categories': [f'cat-{i}' for i in range(12)],
            'url_source': 'https://example.com',
            'url': 'https://example.com/doc',
            'extended': {'rank_score': 0.9, 'debug': 'drop me'},
        }
        for _ in range(shared_llm.MAX_TOOL_RESULT_ITEMS + 2)  # type: ignore[attr-defined]
    ]

    payload = shared_llm._serialize_tool_result(  # type: ignore[attr-defined]
        documents,
        tool_name='query_arxiv_tool',
    )
    parsed = json.loads(payload)

    assert len(parsed) == shared_llm.MAX_TOOL_RESULT_ITEMS  # type: ignore[attr-defined]
    assert 'introduction' not in parsed[0]
    assert 'extended' not in parsed[0]
    assert len(parsed[0]['authors']) == (
        shared_llm.MAX_AUTHORS_AND_ORGS + 1  # type: ignore[attr-defined]
    )
    assert len(parsed[0]['organizations']) == (
        shared_llm.MAX_AUTHORS_AND_ORGS + 1  # type: ignore[attr-defined]
    )
    assert len(parsed[0]['categories']) == 8
    assert parsed[0]['abstract'].endswith('...[truncated]')


def test_serialize_pubmed_tool_result_uses_template_fields():
    payload = shared_llm._serialize_tool_result(  # type: ignore[attr-defined]
        [{
            'id': 'PMCID:PMC123',
            'title': 'PubMed title',
            'abstract': 'summary',
            'authors': ['Alice'],
            'journal': 'Example Journal',
            'doi': '10.1000/example',
            'categories': ['Medicine'],
            'publish_date': '2026-04-27',
            'citation_count': 3,
            'url': 'https://example.com/doc',
            'url_source': 'https://pubmed.ncbi.nlm.nih.gov/123/',
            'extended': {
                'pmid': '456',
                'reference_count': 99,
                'pmcid': 'PMC123',
                'impact_meta': {'drop': True},
            },
        }],
        tool_name='query_pubmed_tool',
    )
    parsed = json.loads(payload)

    assert parsed == [{
        'id': 'PMCID:PMC123',
        'title': 'PubMed title',
        'abstract': 'summary',
        'authors': ['Alice'],
        'journal': 'Example Journal',
        'doi': '10.1000/example',
        'categories': ['Medicine'],
        'publish_date': '2026-04-27',
        'citation_count': 3,
        'extended': {
            'pmid': '456',
        },
        'url': 'https://example.com/doc',
        'url_source': 'https://pubmed.ncbi.nlm.nih.gov/123/',
    }]


def test_serialize_policy_tool_result_uses_template_fields():
    payload = shared_llm._serialize_tool_result(  # type: ignore[attr-defined]
        [{
            'id': 'Policy:US-CA:abc',
            'title': 'Policy title',
            'abstract': 'summary',
            'organizations': ['Example Agency'],
            'categories': ['Guidance'],
            'journal': 'agency-source',
            'publish_date': '2026-04-27',
            'url': 'https://example.com/doc',
            'url_source': 'https://example.com/source',
            'extended': {
                'issuing_body': 'Example Agency',
                'jurisdiction_code': 'US-CA',
                'jurisdiction_name': 'California',
                'instrument': 'Guidance',
                'bindingness': 'nonbinding',
                'binding_scope': 'statewide',
                'doc_status': 'current',
                'top_chunk_content': 'drop me',
            },
        }],
        tool_name='query_policy_tool',
    )
    parsed = json.loads(payload)

    assert parsed == [{
        'id': 'Policy:US-CA:abc',
        'title': 'Policy title',
        'abstract': 'summary',
        'publish_date': '2026-04-27',
        'journal': 'agency-source',
        'url': 'https://example.com/doc',
        'extended': {
            'issuing_body': 'Example Agency',
            'jurisdiction_code': 'US-CA',
            'jurisdiction_name': 'California',
            'instrument': 'Guidance',
            'bindingness': 'nonbinding',
            'binding_scope': 'statewide',
            'doc_status': 'current',
        },
    }]
