import lib.db as db


def test_build_phrase_query_returns_plain_term():
    assert db.build_phrase_query('cuda') == 'cuda'


def test_keyword_query_uses_phrase_or_semantics():
    query = db.build_keyword_query(
        ['cuda', 'graph neural networks', 'cuda'],
        base_weight=1.0,
    )

    assert query == 'cuda OR graph neural networks'


def test_multi_field_query_reuses_shared_query_text():
    query = db.build_multi_field_query(
        ['cuda', 'nvidia'],
        {
            'title': 1.2,
            'abstract': 1.1,
        },
    )

    assert query == 'cuda OR nvidia'


def test_candidate_k_expands_final_limit():
    assert db.bm25_candidate_k(10) == 50
    assert db.bm25_candidate_k(10, multiplier=3) == 30
