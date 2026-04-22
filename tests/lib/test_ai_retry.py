import asyncio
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
