import pytest

from api.auth.service import AuthSettings


pytestmark = pytest.mark.unit


def test_redirect_uri_uses_api_public_root(monkeypatch):
    monkeypatch.setenv('CLIENT_ID', 'test-client')
    monkeypatch.setenv('API_PUBLIC_ROOT', 'https://commons.kalos.art/')

    settings = AuthSettings.from_env()

    assert settings.redirect_uri == (
        'https://commons.kalos.art/api/auth/callback'
    )


def test_redirect_uri_falls_back_to_api_server_port(monkeypatch):
    monkeypatch.setenv('CLIENT_ID', 'test-client')
    monkeypatch.delenv('API_PUBLIC_ROOT', raising=False)
    monkeypatch.setenv('API_SERVER_PORT', '18081')

    settings = AuthSettings.from_env()

    assert settings.redirect_uri == 'http://localhost:18081/api/auth/callback'


def test_auth_endpoints_are_derived_from_auth_root(monkeypatch):
    monkeypatch.setenv('CLIENT_ID', 'test-client')
    monkeypatch.setenv('AUTH_ROOT', 'https://auth.example.test/hydra/')

    settings = AuthSettings.from_env()

    assert settings.auth_url == 'https://auth.example.test/hydra/oauth2/auth'
    assert settings.token_url == 'https://auth.example.test/hydra/oauth2/token'
    assert settings.issuer == 'https://auth.example.test/hydra'
    assert settings.userinfo_url == 'https://auth.example.test/hydra/userinfo'
