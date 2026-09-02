from types import SimpleNamespace

import pytest
from a2a.server.routes.common import DefaultServerCallContextBuilder
from httpx import ASGITransport, AsyncClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import api.auth.a2a_api_key_middleware as middleware_module
from api.auth.a2a_api_key_middleware import A2ABearerAuthMiddleware
from api.auth.service import AuthLevel


pytestmark = pytest.mark.unit


@pytest.fixture
def anyio_backend():
    return 'asyncio'


class _FakeAuthManager:
    def __init__(self, identity):
        self.identity = identity

    def auth_dependency(self):
        async def dependency(_request, _authorization):
            return self.identity

        return dependency


def _app(
    *,
    auth_manager=None,
    guard_disabled: bool = False,
) -> Starlette:
    async def owner(request: Request) -> JSONResponse:
        context = DefaultServerCallContextBuilder().build(request)
        return JSONResponse(
            {
                'owner': context.user.user_name,
                'authenticated': context.user.is_authenticated,
                'auth_scopes': sorted(context.state['auth'].scopes),
            }
        )

    app = Starlette(routes=[Route('/a2a', owner, methods=['POST'])])
    app.add_middleware(
        A2ABearerAuthMiddleware,
        rpc_path='/a2a',
        auth_manager=auth_manager,
        guard_disabled=guard_disabled,
    )
    return app


async def _post(
    *,
    headers: dict[str, str] | None = None,
    auth_manager=None,
    guard_disabled: bool = False,
):
    async with AsyncClient(
        transport=ASGITransport(
            app=_app(
                auth_manager=auth_manager,
                guard_disabled=guard_disabled,
            )
        ),
        base_url='http://testserver',
    ) as client:
        return await client.post('/a2a', headers=headers)


@pytest.mark.anyio
async def test_llm_headers_reach_a2a_context_as_distinct_owners():
    first = await _post(headers={'OPENAI_API_KEY': 'first-token'})
    repeated = await _post(headers={'OPENAI_API_KEY': 'first-token'})
    second = await _post(headers={'OPENAI_API_KEY': 'second-token'})

    assert first.status_code == 200
    assert repeated.status_code == 200
    assert second.status_code == 200
    first_owner = first.json()['owner']
    assert first_owner == repeated.json()['owner']
    assert first_owner != second.json()['owner']
    assert first_owner.startswith('llm:')
    assert 'first-token' not in first_owner
    assert first.json()['authenticated'] is True
    assert first.json()['auth_scopes'] == ['authenticated']


@pytest.mark.anyio
async def test_llm_bearer_bypass_reaches_a2a_context():
    response = await _post(
        headers={'Authorization': 'Bearer llm::query-token'},
    )

    assert response.status_code == 200
    owner = response.json()['owner']
    assert owner == A2ABearerAuthMiddleware._llm_owner('query-token')


@pytest.mark.anyio
async def test_api_keys_for_same_subject_share_owner(monkeypatch):
    async def fake_verify_api_key_token(token):
        user_sub = 'user-123' if token != 'third.key' else 'user-456'
        return SimpleNamespace(
            id=f'id-{token}',
            key_prefix=token,
            user_sub=user_sub,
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

    first = await _post(
        headers={'Authorization': 'Bearer first.key'},
    )
    second = await _post(
        headers={'Authorization': 'Bearer second.key'},
    )
    third = await _post(
        headers={'Authorization': 'Bearer third.key'},
    )

    assert first.json()['owner'] == 'sub:user-123'
    assert second.json()['owner'] == 'sub:user-123'
    assert third.json()['owner'] == 'sub:user-456'


@pytest.mark.anyio
async def test_anonymous_session_uses_unauthenticated_session_owner():
    auth_manager = _FakeAuthManager(
        {
            'auth_level': AuthLevel.ANONYMOUS.value,
            'session_id': 'session-123',
            'via': 'anonymous_session',
        }
    )

    response = await _post(auth_manager=auth_manager)

    assert response.status_code == 200
    assert response.json() == {
        'owner': 'session:session-123',
        'authenticated': False,
        'auth_scopes': [],
    }


@pytest.mark.anyio
async def test_identity_without_stable_owner_is_rejected():
    auth_manager = _FakeAuthManager(
        {
            'auth_level': AuthLevel.ANONYMOUS.value,
            'session_id': None,
            'via': 'anonymous',
        }
    )

    response = await _post(auth_manager=auth_manager)

    assert response.status_code == 401
    assert response.json() == {
        'detail': 'Authentication did not provide a stable task owner'
    }


@pytest.mark.anyio
async def test_guard_disabled_uses_non_empty_development_owner():
    response = await _post(guard_disabled=True)

    assert response.status_code == 200
    assert response.json() == {
        'owner': 'dev:disabled',
        'authenticated': True,
        'auth_scopes': ['authenticated'],
    }
