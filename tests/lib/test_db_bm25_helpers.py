from datetime import date
import json

import lib.db as db
import lib.sql as sql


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
        {'title': 1.2, 'abstract': 1.1},
    )
    assert query == 'cuda OR nvidia'


def test_candidate_k_expands_final_limit():
    assert db.bm25_candidate_k(10) == 50
    assert db.bm25_candidate_k(10, multiplier=3) == 30


def _arxiv_search(**overrides):
    arguments = {
        'table_name': 'commons.data_arxiv',
        'bm25_index_name': (
            'commons.data_arxiv__title_abstract__field_aware_bm25_idx'
        ),
        'bm25_fields': ['title', 'abstract'],
        'bm25_field_weights': [2.0, 1.0],
        'bm25_candidate_k': 50,
        'semantic_score_max': 1.0,
        'semantic_weight': 0.9,
        'recency_weight': 0.1,
        'recency_window_days': 365,
        'keywords': ['graph retrieval'],
        'categories': [],
        'organizations': [],
        'date_range_start': 0,
        'date_range_end': 99999999,
        'min_date_range': 0,
        'max_date_range': 99999999,
        'final_k': 20,
    }
    arguments.update(overrides)
    return sql.build_hybrid_search_arxiv_sql(**arguments)


def test_arxiv_search_uses_structured_filtered_topk():
    generated_sql, values = _arxiv_search(
        categories=['cs.LG'],
        organizations=['Stanford'],
        date_range_start=20240101,
        date_range_end=20241231,
    )
    filters = json.loads(values[-1])

    assert 'ii42_search(' in generated_sql
    assert 'allowed_tids' not in generated_sql
    assert '50::int4 AS candidate_k' in generated_sql
    assert filters == {
        'publish_date': {'range': {'gte': 20240101, 'lte': 20241231}},
        'categories': {'overlap': ['cs.LG']},
        'organizations': {'ilike_any': ['%Stanford%']},
    }


def test_arxiv_search_without_filter_uses_unified_index():
    generated_sql, values = _arxiv_search()

    assert 'ii42_search(' in generated_sql
    assert '%s::jsonb AS filters' not in generated_sql
    assert values == (
        'graph retrieval',
        ['title', 'abstract'],
        [2.0, 1.0],
    )


def _pubmed_search(**overrides):
    arguments = {
        'table_name': 'commons.data_pubmed',
        'bm25_index_name': (
            'commons.data_pubmed__title_abstract__field_aware_bm25_idx'
        ),
        'bm25_fields': ['title', 'abstract'],
        'bm25_field_weights': [2.0, 1.0],
        'bm25_candidate_k': 50,
        'semantic_score_max': 1.0,
        'semantic_weight': 0.95,
        'recency_weight': 0.05,
        'recency_window_days': 1825,
        'publish_date_year_sql': lambda expr: f'({expr} / 10000)',
        'publish_date_month_sql': lambda expr: f'(({expr} / 100) % 100)',
        'publish_date_day_sql': lambda expr: f'({expr} % 100)',
        'publish_date_start_sql': lambda expr: f'start({expr})',
        'publish_date_end_sql': lambda expr: f'end({expr})',
        'keywords': ['cancer immunotherapy'],
        'categories': [],
        'journals': [],
        'date_range_start': 0,
        'date_range_end': 0,
        'date_range_start_precision': None,
        'date_range_end_precision': None,
        'final_k': 20,
    }
    arguments.update(overrides)
    return sql.build_hybrid_search_pubmed_sql(**arguments)


def test_pubmed_search_uses_structured_filtered_topk():
    generated_sql, values = _pubmed_search(
        categories=['Review'],
        journals=['Nature'],
        date_range_start=20240101,
        date_range_end=20241231,
        date_range_start_precision='day',
        date_range_end_precision='day',
    )
    filters = json.loads(values[-1])

    assert 'ii42_search(' in generated_sql
    assert 'allowed_tids' not in generated_sql
    assert '50::int4 AS candidate_k' in generated_sql
    assert filters == {
        'publish_date': {'range': {'gte': 20240101, 'lte': 20241231}},
        'categories': {'ilike_any': ['%Review%']},
        'journal_title': {'ilike_any': ['%Nature%']},
    }


def test_pubmed_partial_date_filter_uses_normalized_bounds():
    generated_sql, values = _pubmed_search(
        date_range_start=20260501,
        date_range_end=20260531,
        date_range_start_precision='month',
        date_range_end_precision='month',
    )
    filters = json.loads(values[-1])

    assert 'allowed_tids' not in generated_sql
    assert filters == {
        'publish_date_end_bound': {'range': {'gte': 20260501}},
        'publish_date_start_bound': {'range': {'lte': 20260531}},
    }


def test_pubmed_one_day_boundary_requires_precise_documents():
    _, values = _pubmed_search(
        date_range_start=20260528,
        date_range_end=20260531,
        date_range_start_precision='day',
        date_range_end_precision='month',
    )
    filters = json.loads(values[-1])

    assert filters['publish_date_has_day'] == {'eq': True}


def test_pubmed_month_sql_filter_keeps_interval_semantics():
    filter_sql, values = sql.build_pubmed_filter_sql(
        categories=[],
        journals=[],
        date_range_start=20260501,
        date_range_end=20260531,
        date_range_start_precision='month',
        date_range_end_precision='month',
        publish_date_start_sql=lambda expr: f'start({expr})',
        publish_date_end_sql=lambda expr: f'end({expr})',
        publish_date_day_sql=lambda expr: f'day({expr})',
        article_alias='art',
    )

    assert 'end(art.publish_date) >= %s' in filter_sql
    assert 'start(art.publish_date) <= %s' in filter_sql
    assert values == [date(2026, 5, 1), date(2026, 5, 31)]


def test_pubmed_search_without_filter_uses_unified_index():
    generated_sql, values = _pubmed_search()

    assert 'ii42_search(' in generated_sql
    assert '%s::jsonb AS filters' not in generated_sql
    assert values == (
        'cancer immunotherapy',
        ['title', 'abstract'],
        [2.0, 1.0],
    )


def test_policy_search_uses_document_and_chunk_unified_indexes():
    generated_sql, values = sql.build_hybrid_search_policy_sql(
        doc_table='commons.data_policy_ca',
        chunk_table='commons.data_policy_ca_chunks',
        chunk_doc_id_column='policy_ca_doc_id',
        jurisdiction_table='commons.data_policy_jurisdiction',
        issuing_body_table='commons.data_policy_issuing_body',
        source_table='commons.data_policy_source',
        doc_bm25_index=(
            'commons.data_policy_ca__title_description__field_aware_bm25_idx'
        ),
        chunk_bm25_index='commons.data_policy_ca_chunks__content__bm25_idx',
        bm25_fields=['title', 'description'],
        bm25_field_weights=[2.0, 1.0],
        chunk_candidate_k=50,
        bm25_candidate_k=50,
        published_at_sql='d.publish_date',
        document_prior_penalty_sql='0.0::double precision',
        keywords=['water rights'],
        final_k=20,
    )

    assert generated_sql.count('ii42_search(') == 2
    assert '50::int4 AS doc_candidate_k' in generated_sql
    assert '50::int4 AS chunk_candidate_k' in generated_sql
    assert 'psql_bm25s_' not in generated_sql
    assert 'vchord' not in generated_sql.lower()
    assert values == (
        'water rights',
        ['title', 'description'],
        [2.0, 1.0],
    )
