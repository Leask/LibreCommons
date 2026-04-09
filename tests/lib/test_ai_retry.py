import asyncio
from types import SimpleNamespace

from google.genai import errors as genai_errors
from google.genai import types

import lib.ai as shared_ai


class _FakeGenerateModels:
    def __init__(self):
        self.calls = 0

    async def generate_content(self, **kwargs):
        del kwargs
        self.calls += 1
        if self.calls == 1:
            raise genai_errors.ServerError(
                503,
                {'message': 'temporary overload'},
                None,
            )
        return SimpleNamespace(
            text='ok',
            usage_metadata=SimpleNamespace(
                prompt_token_count=1,
                candidates_token_count=1,
                total_token_count=2,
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
                raise genai_errors.ServerError(
                    503,
                    {'message': 'temporary overload'},
                    None,
                )
                yield None

            return failing_stream()

        async def success_stream():
            yield SimpleNamespace(
                usage_metadata=SimpleNamespace(
                    prompt_token_count=1,
                    candidates_token_count=1,
                    total_token_count=2,
                ),
                candidates=[
                    SimpleNamespace(
                        content=SimpleNamespace(
                            parts=[
                                SimpleNamespace(
                                    text='hello\n',
                                    thought=False,
                                    function_call=None,
                                )
                            ]
                        )
                    )
                ],
            )

        return success_stream()


def test_generate_retries_retryable_model_errors(monkeypatch):
    fake_models = _FakeGenerateModels()
    fake_client = SimpleNamespace(aio=SimpleNamespace(models=fake_models))
    retry_calls = []

    async def fake_sleep_before_retry(label, attempt, exc):
        retry_calls.append((label, attempt, str(exc)))

    monkeypatch.setattr(
        shared_ai,
        'get_client',
        lambda gemini_token=None: fake_client,
    )
    monkeypatch.setattr(shared_ai, '_sleep_before_retry', fake_sleep_before_retry)
    monkeypatch.setattr(shared_ai, 'GEMINI_MAX_RETRY_ATTEMPTS', 2)

    result = asyncio.run(shared_ai.generate('test prompt'))

    assert result == 'ok'
    assert fake_models.calls == 2
    assert len(retry_calls) == 1
    assert retry_calls[0][0] == 'generate'


def test_send_retries_stream_errors_before_output(monkeypatch):
    fake_models = _FakeStreamModels()
    fake_client = SimpleNamespace(aio=SimpleNamespace(models=fake_models))
    retry_calls = []

    async def fake_sleep_before_retry(label, attempt, exc):
        retry_calls.append((label, attempt, str(exc)))

    async def collect_output():
        chunks = []
        contents = [
            types.Content(
                role='user',
                parts=[types.Part.from_text(text='hello world')],
            )
        ]
        async for chunk in shared_ai.stream_chat_response(contents):
            chunks.append(chunk)
        return ''.join(chunks)

    monkeypatch.setattr(
        shared_ai,
        'get_client',
        lambda gemini_token=None: fake_client,
    )
    monkeypatch.setattr(shared_ai, '_sleep_before_retry', fake_sleep_before_retry)
    monkeypatch.setattr(shared_ai, 'GEMINI_MAX_RETRY_ATTEMPTS', 2)

    result = asyncio.run(collect_output())

    assert result == 'hello\n'
    assert fake_models.calls == 2
    assert len(retry_calls) == 1
    assert retry_calls[0][0] == 'send'
