from types import SimpleNamespace

import pytest
from a2a.server.routes.common import DefaultServerCallContextBuilder
from starlette.requests import Request
from starlette.responses import JSONResponse

import api.auth.a2a_api_key_middleware as middleware_module
from api.auth.a2a_api_key_middleware import A2ABearerAuthMiddleware
from api.auth.service import AuthLevel


pytestmark = [pytest.mark.anyio, pytest.mark.unit]


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def _request(headers=None) -> Request:
    raw_headers = [
        (key.lower().encode('latin-1'), value.encode('latin-1'))
        for key, value in (headers or {}).items()
    ]
    return Request(
        {
            'type': 'http',
            'asgi': {'version': '3.0'},
            'http_version': '1.1',
            'method': 'POST',
            'scheme': 'http',
            'path': '/',
            'raw_path': b'/',
            'query_string': b'',
            'headers': raw_headers,
            'client': ('127.0.0.1', 1234),
            'server': ('testserver', 80),
            'state': {},
        }
    )


async def _owner_response(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            'owner': request.user.display_name,
            'authenticated': request.user.is_authenticated,
        }
    )


def _response_json(response: JSONResponse):
    import json

    return json.loads(response.body)


class _FakeAuthManager:
    def __init__(self, identity):
        self.identity = identity

    def auth_dependency(self):
        async def dependency(_request, _authorization):
            return self.identity

        return dependency


async def test_llm_key_owner_is_stable_hashed_and_isolated():
    middleware = A2ABearerAuthMiddleware(
        _owner_response,
        rpc_path='/',
    )
    first = await middleware.dispatch(
        _request({'AZURE_OPENAI_API_KEY': 'first-secret'}),
        _owner_response,
    )
    repeat = await middleware.dispatch(
        _request({'AZURE_OPENAI_API_KEY': 'first-secret'}),
        _owner_response,
    )
    second = await middleware.dispatch(
        _request({'AZURE_OPENAI_API_KEY': 'second-secret'}),
        _owner_response,
    )

    first_body = _response_json(first)
    repeat_body = _response_json(repeat)
    second_body = _response_json(second)
    assert first_body['owner'] == repeat_body['owner']
    assert first_body['owner'] != second_body['owner']
    assert first_body['owner'].startswith('llm:')
    assert 'first-secret' not in first_body['owner']
    assert first_body['authenticated'] is True


async def test_llm_bearer_owner_reaches_a2a_sdk_context():
    captured = {}

    async def sdk_context_response(request: Request) -> JSONResponse:
        context = DefaultServerCallContextBuilder().build(request)
        captured['owner'] = context.user.user_name
        captured['authenticated'] = context.user.is_authenticated
        return JSONResponse({'ok': True})

    middleware = A2ABearerAuthMiddleware(
        sdk_context_response,
        rpc_path='/',
    )

    response = await middleware.dispatch(
        _request({'authorization': 'Bearer llm::test-secret'}),
        sdk_context_response,
    )

    assert response.status_code == 200
    assert captured['owner'].startswith('llm:')
    assert 'test-secret' not in captured['owner']
    assert captured['authenticated'] is True


async def test_api_keys_for_same_subject_share_owner(monkeypatch):
    async def fake_verify_api_key_token(token):
        return SimpleNamespace(
            id=f'id-{token}',
            key_prefix=token,
            user_sub='user-123',
        )

    async def fake_record_a2a_usage(_user_sub, *, message_count):
        assert message_count == 1

    monkeypatch.setattr(
        middleware_module,
        'verify_api_key_token',
        fake_verify_api_key_token,
    )
    monkeypatch.setattr(
        middleware_module,
        'record_a2a_usage',
        fake_record_a2a_usage,
    )
    middleware = A2ABearerAuthMiddleware(
        _owner_response,
        rpc_path='/',
    )

    first = await middleware.dispatch(
        _request({'authorization': 'Bearer first.key'}),
        _owner_response,
    )
    second = await middleware.dispatch(
        _request({'authorization': 'Bearer second.key'}),
        _owner_response,
    )

    assert _response_json(first)['owner'] == 'sub:user-123'
    assert _response_json(second)['owner'] == 'sub:user-123'


async def test_anonymous_session_uses_session_owner():
    auth_manager = _FakeAuthManager(
        {
            'auth_level': AuthLevel.ANONYMOUS.value,
            'session_id': 'session-123',
            'via': 'anonymous_session',
        }
    )
    middleware = A2ABearerAuthMiddleware(
        _owner_response,
        rpc_path='/',
        auth_manager=auth_manager,
    )

    response = await middleware.dispatch(_request(), _owner_response)

    assert _response_json(response) == {
        'owner': 'session:session-123',
        'authenticated': False,
    }


async def test_identity_without_stable_owner_is_rejected():
    auth_manager = _FakeAuthManager(
        {
            'auth_level': AuthLevel.ANONYMOUS.value,
            'session_id': None,
            'via': 'anonymous',
        }
    )
    middleware = A2ABearerAuthMiddleware(
        _owner_response,
        rpc_path='/',
        auth_manager=auth_manager,
    )

    response = await middleware.dispatch(_request(), _owner_response)

    assert response.status_code == 401
    assert _response_json(response) == {
        'detail': 'Authentication did not provide a stable task owner'
    }


async def test_guard_disabled_uses_non_empty_development_owner():
    middleware = A2ABearerAuthMiddleware(
        _owner_response,
        rpc_path='/',
        guard_disabled=True,
    )

    response = await middleware.dispatch(_request(), _owner_response)

    assert _response_json(response) == {
        'owner': 'dev:disabled',
        'authenticated': True,
    }
