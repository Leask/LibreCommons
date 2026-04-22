import asyncio
import json
import time
from types import SimpleNamespace

import httpx

import lib.ai as shared_ai


class _FakeGenerateModels:
    def __init__(self):
        self.calls = 0

    async def generate_content(self, **kwargs):
        del kwargs
        self.calls += 1
        if self.calls == 1:
            raise httpx.ReadTimeout('temporary overload')
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content='ok'),
                )
            ],
            usage=SimpleNamespace(
                prompt_tokens=1,
                completion_tokens=1,
                total_tokens=2,
            ),
        )


class _FakeStreamModels:
    def __init__(self):
        self.calls = 0

    async def generate_content_stream(self, **kwargs):
        del kwargs
        self.calls += 1
        if self.calls == 1:
            async def failing_stream():
                raise httpx.ReadTimeout('temporary overload')
                yield None

            return failing_stream()

        async def success_stream():
            yield SimpleNamespace(
                usage=SimpleNamespace(
                    prompt_tokens=1,
                    completion_tokens=1,
                    total_tokens=2,
                ),
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(
                            content='hello\n',
                            tool_calls=None,
                        )
                    )
                ],
            )

        return success_stream()


def test_generate_retries_retryable_model_errors(monkeypatch):
    fake_models = _FakeGenerateModels()
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=fake_models.generate_content,
            )
        )
    )
    retry_calls = []

    async def fake_sleep_before_retry(label, attempt, exc):
        retry_calls.append((label, attempt, str(exc)))

    monkeypatch.setattr(
        shared_ai,
        'get_client',
        lambda llm_api_key=None: fake_client,
    )
    monkeypatch.setattr(shared_ai, '_sleep_before_retry', fake_sleep_before_retry)
    monkeypatch.setattr(shared_ai, 'MODEL_MAX_RETRY_ATTEMPTS', 2)

    result = asyncio.run(shared_ai.generate('test prompt'))

    assert result == 'ok'
    assert fake_models.calls == 2
    assert len(retry_calls) == 1
    assert retry_calls[0][0] == 'generate'


def test_send_retries_stream_errors_before_output(monkeypatch):
    fake_models = _FakeStreamModels()
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=fake_models.generate_content_stream,
            )
        )
    )
    retry_calls = []

    async def fake_sleep_before_retry(label, attempt, exc):
        retry_calls.append((label, attempt, str(exc)))

    async def collect_output():
        chunks = []
        contents = [{'role': 'user', 'content': 'hello world'}]
        async for chunk in shared_ai.stream_chat_response(contents):
            chunks.append(chunk)
        return ''.join(chunks)

    monkeypatch.setattr(
        shared_ai,
        'get_client',
        lambda llm_api_key=None: fake_client,
    )
    monkeypatch.setattr(shared_ai, '_sleep_before_retry', fake_sleep_before_retry)
    monkeypatch.setattr(shared_ai, 'MODEL_MAX_RETRY_ATTEMPTS', 2)

    result = asyncio.run(collect_output())

    assert result == 'hello\n'
    assert fake_models.calls == 2
    assert len(retry_calls) == 1
    assert retry_calls[0][0] == 'send'


def test_send_executes_parallel_tool_calls_concurrently(monkeypatch):
    class _FakeStreamingCompletions:
        def __init__(self):
            self.calls = 0

        async def create(self, **kwargs):
            del kwargs
            self.calls += 1

            if self.calls == 1:
                async def tool_stream():
                    yield SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                delta=SimpleNamespace(
                                    content='',
                                    tool_calls=[
                                        SimpleNamespace(
                                            index=0,
                                            id='call_0',
                                            type='function',
                                            function=SimpleNamespace(
                                                name='slow_tool',
                                                arguments=json.dumps({'delay': 0.2}),
                                            ),
                                        ),
                                        SimpleNamespace(
                                            index=1,
                                            id='call_1',
                                            type='function',
                                            function=SimpleNamespace(
                                                name='slow_tool',
                                                arguments=json.dumps({'delay': 0.2}),
                                            ),
                                        ),
                                    ],
                                )
                            )
                        ],
                        usage=SimpleNamespace(
                            prompt_tokens=1,
                            completion_tokens=1,
                            total_tokens=2,
                        ),
                    )

                return tool_stream()

            async def final_stream():
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(
                                content='done\n',
                                tool_calls=None,
                            )
                        )
                    ],
                    usage=SimpleNamespace(
                        prompt_tokens=2,
                        completion_tokens=1,
                        total_tokens=3,
                    ),
                )

            return final_stream()

    async def slow_tool(delay: float) -> str:
        await asyncio.sleep(delay)
        return f'slept {delay}'

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=_FakeStreamingCompletions(),
        )
    )
    original_tools = list(shared_ai.tools)

    async def collect_output():
        chunks = []
        contents = [{'role': 'user', 'content': 'hello world'}]
        async for chunk in shared_ai.stream_chat_response(contents):
            chunks.append(chunk)
        return ''.join(chunks)

    monkeypatch.setattr(
        shared_ai,
        'get_client',
        lambda llm_api_key=None: fake_client,
    )

    try:
        shared_ai.tools[:] = []
        shared_ai.register_tool(slow_tool)

        started = time.perf_counter()
        result = asyncio.run(collect_output())
        elapsed = time.perf_counter() - started
    finally:
        shared_ai.tools[:] = original_tools

    assert result == 'done\n'
    assert elapsed < 0.35


def test_serialize_tool_result_truncates_web_search_payload():
    result = shared_ai._serialize_tool_result(  # type: ignore[attr-defined]
        'x' * (shared_ai.MAX_WEB_SEARCH_RESULT_CHARS + 200),  # type: ignore[attr-defined]
        tool_name='web_search',
    )

    assert len(result) < shared_ai.MAX_WEB_SEARCH_RESULT_CHARS + 64  # type: ignore[attr-defined]
    assert result.endswith('...[truncated]')


def test_serialize_tool_result_compacts_search_documents():
    documents = [
        {
            'id': 'arxiv:1234.56789',
            'title': 'Test title',
            'abstract': 'a' * 3000,
            'introduction': 'b' * 3000,
            'authors': [f'Author {i}' for i in range(12)],
            'categories': [f'cat-{i}' for i in range(12)],
            'url_source': 'https://example.com',
        }
        for _ in range(shared_ai.MAX_TOOL_RESULT_ITEMS + 2)  # type: ignore[attr-defined]
    ]

    payload = shared_ai._serialize_tool_result(  # type: ignore[attr-defined]
        documents,
        tool_name='query_arxiv_tool',
    )
    parsed = json.loads(payload)

    assert len(parsed) == shared_ai.MAX_TOOL_RESULT_ITEMS  # type: ignore[attr-defined]
    assert 'introduction' not in parsed[0]
    assert len(parsed[0]['authors']) == 8
    assert len(parsed[0]['categories']) == 8
    assert parsed[0]['abstract'].endswith('...[truncated]')
