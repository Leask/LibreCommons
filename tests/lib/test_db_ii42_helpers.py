import json
from pathlib import Path

import lib.db as db
import lib.sql as sql


BOOTSTRAP_INDEXES = (
    Path(__file__).resolve().parents[2]
    / 'scripts'
    / 'bootstrap_commons_indexes.sql'
)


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


def test_sys_chunks_bootstrap_creates_ii42_index():
    combined = BOOTSTRAP_INDEXES.read_text()

    assert 'sys_chunks__content__bm25_idx' in combined
    assert 'USING ii42 (content)' in combined
    assert 'runtime_precision=fp16' in combined
    assert "auto_preload='20'" in combined
    assert 'rabitq8' not in combined


def _arxiv_search(**overrides):
    arguments = {
        'table_name': 'commons.data_arxiv',
        'ii42_index_name': (
            'commons.data_arxiv__title_abstract__field_aware_bm25_idx'
        ),
        'ii42_fields': ['title', 'abstract'],
        'ii42_field_weights': [2.0, 1.0],
        'ii42_candidate_k': 50,
        'retrieval_weight': 0.9,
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

    assert 'ii42_search(' in generated_sql
    assert '%s::jsonb AS filters' in generated_sql
    assert 'params.filters' in generated_sql
    assert '50::int4' in generated_sql
    assert 'scope.allowed_tids' not in generated_sql
    assert 'filter_scope AS MATERIALIZED' not in generated_sql
    assert 'filter_fallback AS MATERIALIZED' not in generated_sql
    assert values[:3] == (
        'graph retrieval',
        ['title', 'abstract'],
        [2.0, 1.0],
    )
    assert json.loads(values[3]) == {
        'publish_date': {
            'range': {'gte': 20240101, 'lte': 20241231},
        },
        'categories': {'ilike_any': ['%cs.LG%']},
        'organizations': {'ilike_any': ['%Stanford%']},
    }


def test_arxiv_search_without_filter_uses_unified_index():
    generated_sql, values = _arxiv_search()

    assert 'ii42_search(' in generated_sql
    assert '%s::jsonb AS filters' not in generated_sql
    assert 'scope.allowed_tids' not in generated_sql
    assert values == (
        'graph retrieval',
        ['title', 'abstract'],
        [2.0, 1.0],
    )


def _pubmed_search(**overrides):
    arguments = {
        'table_name': 'commons.data_pubmed',
        'ii42_index_name': (
            'commons.data_pubmed__title_abstract__field_aware_bm25_idx'
        ),
        'ii42_fields': ['title', 'abstract'],
        'ii42_field_weights': [2.0, 1.0],
        'ii42_candidate_k': 50,
        'retrieval_weight': 0.95,
        'recency_weight': 0.05,
        'recency_window_days': 1825,
        'publish_date_year_sql': lambda expr: f'({expr} / 10000)',
        'publish_date_month_sql': lambda expr: f'(({expr} / 100) % 100)',
        'publish_date_day_sql': lambda expr: f'({expr} % 100)',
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

    assert 'ii42_search(' in generated_sql
    assert '%s::jsonb AS filters' in generated_sql
    assert 'params.filters' in generated_sql
    assert '50::int4' in generated_sql
    assert 'scope.allowed_tids' not in generated_sql
    assert 'filter_scope AS MATERIALIZED' not in generated_sql
    assert 'filter_fallback AS MATERIALIZED' not in generated_sql
    assert values[:3] == (
        'cancer immunotherapy',
        ['title', 'abstract'],
        [2.0, 1.0],
    )
    assert json.loads(values[3]) == {
        'publish_date': {
            'range': {'gte': 20240101, 'lte': 20241231},
        },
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

    assert 'scope.allowed_tids' not in generated_sql
    assert '%s::jsonb AS filters' in generated_sql
    assert json.loads(values[-1]) == {
        'publish_date_end_bound': {'range': {'gte': 20260501}},
        'publish_date_start_bound': {'range': {'lte': 20260531}},
    }


def test_pubmed_zero_partial_dates_expand_to_real_boundaries():
    generated_sql, values = _pubmed_search(
        date_range_start=20260000,
        date_range_end=20260500,
        date_range_start_precision='year',
        date_range_end_precision='month',
    )

    assert 'scope.allowed_tids' not in generated_sql
    assert '%s::jsonb AS filters' in generated_sql
    assert json.loads(values[-1]) == {
        'publish_date_end_bound': {'range': {'gte': 20260101}},
        'publish_date_start_bound': {'range': {'lte': 20260531}},
    }


def test_pubmed_one_day_boundary_requires_precise_documents():
    generated_sql, values = _pubmed_search(
        date_range_start=20260528,
        date_range_end=20260531,
        date_range_start_precision='day',
        date_range_end_precision='month',
    )

    assert '%s::jsonb AS filters' in generated_sql
    assert 'scope.allowed_tids' not in generated_sql
    assert json.loads(values[-1]) == {
        'publish_date_end_bound': {'range': {'gte': 20260528}},
        'publish_date_start_bound': {'range': {'lte': 20260531}},
        'publish_date_has_day': {'eq': True},
    }


def test_pubmed_month_sql_filter_accepts_zero_day_start():
    filter_sql, values = sql.build_pubmed_filter_sql(
        categories=[],
        journals=[],
        date_range_start=20260500,
        date_range_end=20260531,
        date_range_start_precision='month',
        date_range_end_precision='day',
        article_alias='art',
    )

    assert 'art.publish_date_end_bound >= %s' in filter_sql
    assert 'art.publish_date_start_bound <= %s' in filter_sql
    assert 'art.publish_date_has_day IS TRUE' in filter_sql
    assert 'make_date' not in filter_sql
    assert values == [20260501, 20260531]


def test_pubmed_month_sql_filter_keeps_interval_semantics():
    filter_sql, values = sql.build_pubmed_filter_sql(
        categories=[],
        journals=[],
        date_range_start=20260501,
        date_range_end=20260531,
        date_range_start_precision='month',
        date_range_end_precision='month',
        article_alias='art',
    )

    assert 'art.publish_date_end_bound >= %s' in filter_sql
    assert 'art.publish_date_start_bound <= %s' in filter_sql
    assert 'make_date' not in filter_sql
    assert values == [20260501, 20260531]


def test_pubmed_search_without_filter_uses_unified_index():
    generated_sql, values = _pubmed_search()

    assert 'ii42_search(' in generated_sql
    assert '%s::jsonb AS filters' not in generated_sql
    assert 'scope.allowed_tids' not in generated_sql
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
        doc_ii42_index=(
            'commons.data_policy_ca__title_description__field_aware_bm25_idx'
        ),
        chunk_ii42_index='commons.data_policy_ca_chunks__content__bm25_idx',
        ii42_fields=['title', 'description'],
        ii42_field_weights=[2.0, 1.0],
        chunk_candidate_k=50,
        ii42_candidate_k=50,
        published_at_sql='d.publish_date',
        document_prior_penalty_sql='0.0::double precision',
        keywords=['water rights'],
        final_k=20,
    )

    assert generated_sql.count('ii42_search(') == 2
    assert 'ORDER BY doc_ii42_score DESC' in generated_sql
    assert 'ORDER BY chunk_ii42_score DESC' in generated_sql
    assert generated_sql.count('LIMIT 51') == 2
    assert generated_sql.count('LIMIT 50') == 2
    assert 'unseen_fusion_upper_bound' in generated_sql
    assert 'policy_fusion_certified' in generated_sql
    normalized_sql = ' '.join(generated_sql.split())
    assert (
        'MIN(ranked.fusion_score) '
        '> frontier.unseen_fusion_upper_bound'
    ) in normalized_sql
    assert 'psql_bm25s_' not in generated_sql
    assert 'vchord' not in generated_sql.lower()
    assert values == (
        'water rights',
        ['title', 'description'],
        [2.0, 1.0],
        'water rights',
    )
