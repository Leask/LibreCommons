from starlette.applications import Starlette

import api.service as service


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
