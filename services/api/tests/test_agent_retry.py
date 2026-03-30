import asyncio
from types import SimpleNamespace

import lib.agent as agent


class _RetryableModelError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class _FakeGenerateModels:
    def __init__(self):
        self.calls = 0

    async def create(self, **kwargs):
        del kwargs
        self.calls += 1
        if self.calls == 1:
            raise _RetryableModelError(503, 'temporary overload')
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

    async def create(self, **kwargs):
        del kwargs
        self.calls += 1
        if self.calls == 1:
            async def failing_stream():
                raise _RetryableModelError(503, 'temporary overload')
                yield None

            return failing_stream()

        async def success_stream():
            yield SimpleNamespace(
                usage=None,
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(
                            content='hello\n',
                            tool_calls=None,
                        )
                    )
                ],
            )
            yield SimpleNamespace(
                usage=SimpleNamespace(
                    prompt_tokens=1,
                    completion_tokens=1,
                    total_tokens=2,
                ),
                choices=[],
            )

        return success_stream()


def test_generate_retries_retryable_model_errors(monkeypatch):
    fake_models = _FakeGenerateModels()
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=fake_models)
    )
    retry_calls = []

    async def fake_sleep_before_retry(label, attempt, exc):
        retry_calls.append((label, attempt, str(exc)))

    monkeypatch.setattr(agent, 'get_client', lambda gemini_token=None: fake_client)
    monkeypatch.setattr(agent, '_sleep_before_retry', fake_sleep_before_retry)
    monkeypatch.setattr(agent, 'MODEL_MAX_RETRY_ATTEMPTS', 2)

    result = asyncio.run(agent.generate('test prompt'))

    assert result == 'ok'
    assert fake_models.calls == 2
    assert len(retry_calls) == 1
    assert retry_calls[0][0] == 'generate'


def test_send_retries_stream_errors_before_output(monkeypatch):
    fake_models = _FakeStreamModels()
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=fake_models)
    )
    retry_calls = []

    async def fake_prepare_request(session_id, message, system_instruction=None):
        del session_id, message, system_instruction
        return 'session-1', []

    async def fake_add_chat_history_async(**kwargs):
        del kwargs
        return None

    async def fake_sleep_before_retry(label, attempt, exc):
        retry_calls.append((label, attempt, str(exc)))

    async def collect_output():
        chunks = []
        async for chunk in agent.send('session-1', 'hello world'):
            chunks.append(chunk)
        return ''.join(chunks)

    monkeypatch.setattr(agent, 'get_client', lambda gemini_token=None: fake_client)
    monkeypatch.setattr(agent, '_prepare_request', fake_prepare_request)
    monkeypatch.setattr(
        agent,
        'add_chat_history_async',
        fake_add_chat_history_async,
    )
    monkeypatch.setattr(agent, '_sleep_before_retry', fake_sleep_before_retry)
    monkeypatch.setattr(agent, 'MODEL_MAX_RETRY_ATTEMPTS', 2)

    result = asyncio.run(collect_output())

    assert result == 'hello\n'
    assert fake_models.calls == 2
    assert len(retry_calls) == 1
    assert retry_calls[0][0] == 'send'
