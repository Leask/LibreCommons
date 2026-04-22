from pathlib import Path

import pytest

import lib.reranker as reranker


def test_ensure_reranker_ready_requires_project_id(monkeypatch, tmp_path):
    credentials = tmp_path / 'google-creds.json'
    credentials.write_text('{}', encoding='utf-8')
    monkeypatch.delenv('GOOGLE_RERANK_PROJECT_ID', raising=False)
    monkeypatch.setenv(
        'GOOGLE_APPLICATION_CREDENTIALS',
        str(credentials),
    )

    with pytest.raises(EnvironmentError, match='GOOGLE_RERANK_PROJECT_ID'):
        reranker.ensure_reranker_ready()


def test_ensure_reranker_ready_requires_credentials_path(monkeypatch):
    monkeypatch.setenv('GOOGLE_RERANK_PROJECT_ID', 'demo-project')
    monkeypatch.delenv('GOOGLE_APPLICATION_CREDENTIALS', raising=False)

    with pytest.raises(
        EnvironmentError,
        match='GOOGLE_APPLICATION_CREDENTIALS',
    ):
        reranker.ensure_reranker_ready()


def test_ensure_reranker_ready_requires_credentials_file(monkeypatch):
    monkeypatch.setenv('GOOGLE_RERANK_PROJECT_ID', 'demo-project')
    monkeypatch.setenv(
        'GOOGLE_APPLICATION_CREDENTIALS',
        '/tmp/does-not-exist.json',
    )

    with pytest.raises(
        EnvironmentError,
        match='must point to an existing file',
    ):
        reranker.ensure_reranker_ready()


def test_ensure_reranker_ready_initializes_once(monkeypatch, tmp_path):
    credentials = tmp_path / 'google-creds.json'
    credentials.write_text('{}', encoding='utf-8')
    monkeypatch.setenv('GOOGLE_RERANK_PROJECT_ID', 'demo-project')
    monkeypatch.setenv(
        'GOOGLE_APPLICATION_CREDENTIALS',
        str(credentials),
    )

    calls: list[Path] = []

    def fake_ensure_initialized() -> None:
        calls.append(credentials)

    monkeypatch.setattr(reranker, '_ensure_initialized', fake_ensure_initialized)

    reranker.ensure_reranker_ready()

    assert calls == [credentials]
