import pytest

from lib import bm25_backend


def test_default_backend_is_paradedb(monkeypatch):
    monkeypatch.delenv('BM25_BACKEND', raising=False)

    assert bm25_backend.get_bm25_backend() == 'paradedb'
    assert bm25_backend.build_phrase_query('cuda') == '"cuda"'
    assert bm25_backend.bm25_score_sql('c.id') == 'paradedb.score(c.id)'
    assert bm25_backend.bm25_match_sql('c.content') == 'c.content @@@ %s'


def test_paradedb_query_builders_preserve_weighted_shape(monkeypatch):
    monkeypatch.setenv('BM25_BACKEND', 'paradedb')

    query = bm25_backend.build_multi_field_query(
        ['cuda', 'nvidia'],
        {
            'title': 1.2,
            'abstract': 1.1,
        },
    )

    assert 'title:"cuda"^1.32' in query
    assert 'title:"nvidia"^1.2' in query
    assert 'abstract:"cuda"^1.21' in query
    assert 'abstract:"nvidia"^1.1' in query


def test_psql_bm25s_backend_is_explicitly_blocked_for_now(monkeypatch):
    monkeypatch.setenv('BM25_BACKEND', 'psql_bm25s')

    with pytest.raises(NotImplementedError):
        bm25_backend.build_keyword_query(['cuda'], base_weight=1.0)
