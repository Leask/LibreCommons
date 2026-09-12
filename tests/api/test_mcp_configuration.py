from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

import api.service as service


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def test_mcp_http_app_uses_stateless_transport(monkeypatch):
    captured: dict[str, object] = {}

    def fake_http_app(**kwargs):
        captured.update(kwargs)
        app = Starlette()
        app.state.path = '/'
        return app

    monkeypatch.setattr(service.mcp_server, 'http_app', fake_http_app)

    app = service.build_mcp_http_app()

    assert isinstance(app, Starlette)
    assert captured == {
        'path': '/',
        'stateless_http': True,
    }


@pytest.mark.anyio
@pytest.mark.parametrize('path', ['/api/mcp', '/api/a2a'])
@pytest.mark.parametrize('method', ['GET', 'POST', 'DELETE'])
async def test_protocol_redirect_preserves_https_method_and_body(
    monkeypatch, path, method,
):
    async def receive(request):
        return JSONResponse({
            'method': request.method,
            'body': (await request.body()).decode(),
            'query': request.url.query,
        })

    application = FastAPI()
    protocol = Starlette(routes=[Route(
        '/', receive, methods=['GET', 'POST', 'DELETE'],
    )])
    monkeypatch.setattr(service, 'app', application)
    monkeypatch.setattr(service, 'mcp_http_app', protocol)
    monkeypatch.setattr(service, 'a2a_http_app', protocol)
    service.mount_protocol_apps()
    service.mount_protocol_apps()
    assert len(application.routes) == 8

    # Simulate a TLS-terminating proxy without trusted forwarded headers.
    async def proxy(scope, receive, send):
        await application(dict(scope, scheme='http'), receive, send)

    async with AsyncClient(
        transport=ASGITransport(app=proxy),
        base_url='https://commons.example',
        follow_redirects=True,
    ) as client:
        response = await client.request(
            method, path + '?value=a%2Fb', content='{"jsonrpc":"2.0"}',
        )
    assert response.status_code == 200
    assert len(response.history) == 1
    redirect = response.history[0]
    assert redirect.status_code == 307
    assert redirect.headers['location'] == path + '/?value=a%2Fb'
    assert response.url.scheme == 'https'
    assert response.json() == {
        'method': method,
        'body': '{"jsonrpc":"2.0"}',
        'query': 'value=a%2Fb',
    }
