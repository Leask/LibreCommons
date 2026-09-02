import pytest
from a2a.server.routes.common import DefaultServerCallContextBuilder
from httpx import ASGITransport, AsyncClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import api.auth.a2a_api_key_middleware as middleware_module
from api.auth.a2a_api_key_middleware import A2ABearerAuthMiddleware

pytestmark = pytest.mark.unit


def _request() -> Request:
    return Request(
        {
            'type': 'http',
            'method': 'POST',
            'path': '/a2a',
            'headers': [],
            'query_string': b'',
            'server': ('testserver', 80),
            'client': ('testclient', 123),
            'scheme': 'http',
        }
    )


def _resolved_owner(request: Request) -> str:
    context = DefaultServerCallContextBuilder().build(request)
    assert context.user.is_authenticated
    return context.user.user_name


def _app() -> Starlette:
    async def owner(request: Request) -> JSONResponse:
        return JSONResponse({'owner': _resolved_owner(request)})

    app = Starlette(routes=[Route('/a2a', owner, methods=['POST'])])
    app.add_middleware(A2ABearerAuthMiddleware, rpc_path='/a2a')
    return app


async def _post_owner(headers: dict[str, str]) -> str:
    async with AsyncClient(
        transport=ASGITransport(app=_app()),
        base_url='http://testserver',
    ) as client:
        response = await client.post('/a2a', headers=headers)
    assert response.status_code == 200
    return response.json()['owner']


def test_verified_subject_is_visible_to_a2a_context():
    request = _request()

    A2ABearerAuthMiddleware._set_authenticated_user(request, 'user-a')

    assert _resolved_owner(request) == 'user-a'


def test_distinct_subjects_resolve_to_distinct_task_owners():
    first = _request()
    second = _request()

    A2ABearerAuthMiddleware._set_authenticated_user(first, 'user-a')
    A2ABearerAuthMiddleware._set_authenticated_user(second, 'user-b')

    assert _resolved_owner(first) != _resolved_owner(second)


def test_llm_owner_identifier_does_not_expose_token():
    token = 'test-secret-token'

    owner = A2ABearerAuthMiddleware._llm_owner(token)

    assert owner.startswith('llm:')
    assert token not in owner


def test_llm_owner_identifier_is_stable_and_token_specific():
    first = A2ABearerAuthMiddleware._llm_owner('first-token')
    repeated = A2ABearerAuthMiddleware._llm_owner('first-token')
    second = A2ABearerAuthMiddleware._llm_owner('second-token')

    assert first == repeated
    assert first != second


@pytest.mark.anyio
async def test_llm_headers_reach_a2a_context_as_distinct_owners():
    first = await _post_owner({'OPENAI_API_KEY': 'first-token'})
    second = await _post_owner({'OPENAI_API_KEY': 'second-token'})

    assert first == A2ABearerAuthMiddleware._llm_owner('first-token')
    assert second == A2ABearerAuthMiddleware._llm_owner('second-token')
    assert first != second


@pytest.mark.anyio
async def test_llm_bearer_bypass_reaches_a2a_context():
    owner = await _post_owner(
        {'Authorization': 'Bearer llm::query-token'},
    )

    assert owner == A2ABearerAuthMiddleware._llm_owner('query-token')


@pytest.mark.anyio
async def test_api_keys_reach_a2a_context_as_distinct_owners(monkeypatch):
    async def fake_verify_api_key_token(token: str):
        return type(
            'ApiKeyRecord',
            (),
            {
                'id': f'id-{token}',
                'user_sub': f'user-{token}',
                'key_prefix': token[:2],
            },
        )()

    async def fake_record_a2a_usage(*args, **kwargs):
        return None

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

    first = await _post_owner({'Authorization': 'Bearer first-key'})
    second = await _post_owner({'Authorization': 'Bearer second-key'})

    assert first == 'user-first-key'
    assert second == 'user-second-key'
    assert first != second
