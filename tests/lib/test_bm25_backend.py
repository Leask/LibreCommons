import lib.bm25_backend as bm25_backend


def test_default_backend_is_psql_bm25s(monkeypatch):
    monkeypatch.delenv('BM25_BACKEND', raising=False)

    assert bm25_backend.get_bm25_backend() == 'psql_bm25s'
    assert bm25_backend.build_phrase_query('cuda') == 'cuda'


def test_keyword_query_uses_phrase_or_semantics(monkeypatch):
    monkeypatch.setenv('BM25_BACKEND', 'psql_bm25s')

    query = bm25_backend.build_keyword_query(
        ['cuda', 'graph neural networks', 'cuda'],
        base_weight=1.0,
    )

    assert query == 'cuda OR graph neural networks'


def test_multi_field_query_reuses_shared_query_text(monkeypatch):
    monkeypatch.setenv('BM25_BACKEND', 'psql_bm25s')

    query = bm25_backend.build_multi_field_query(
        ['cuda', 'nvidia'],
        {
            'title': 1.2,
            'abstract': 1.1,
        },
    )

    assert query == 'cuda OR nvidia'


def test_candidate_k_expands_final_limit(monkeypatch):
    monkeypatch.setenv('BM25_BACKEND', 'psql_bm25s')

    assert bm25_backend.bm25_candidate_k(10) == 50
    assert bm25_backend.bm25_candidate_k(10, multiplier=3) == 30
