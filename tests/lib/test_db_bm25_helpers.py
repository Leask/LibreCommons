from datetime import date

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
        {
            'title': 1.2,
            'abstract': 1.1,
        },
    )

    assert query == 'cuda OR nvidia'


def test_candidate_k_expands_final_limit():
    assert db.bm25_candidate_k(10) == 50
    assert db.bm25_candidate_k(10, multiplier=3) == 30


def test_arxiv_hybrid_search_supplements_hard_filter_candidates():
    generated_sql, values = sql.build_hybrid_search_arxiv_sql(
        table_name='commons.data_arxiv',
        vector_column='vector',
        bm25_index_name='commons.data_arxiv__title_abstract__bm25_idx',
        bm25_fields=['title', 'abstract'],
        bm25_field_weights=[2.0, 1.0],
        vector_candidate_k=300,
        bm25_candidate_k=300,
        hybrid_vector_component_sql='0.0::double precision',
        hybrid_bm25_component_sql='0.0::double precision',
        vector_only_sim_sql='0.0::double precision',
        vector_only_component_sql='0.0::double precision',
        semantic_score_max=1.0,
        semantic_weight=0.9,
        recency_weight=0.1,
        recency_window_days=365,
        vector='[0,0,0]',
        keywords=['arxiv papers'],
        categories=['cs.LG'],
        organizations=[],
        date_range_start=20260528,
        date_range_end=20260528,
        min_date_range=0,
        max_date_range=99999999,
        final_k=20,
    )
    compact_sql = ' '.join(generated_sql.split())

    assert 'filter_candidates AS MATERIALIZED' in generated_sql
    assert 'SELECT id FROM filter_candidates' in generated_sql
    assert 'arxiv.publish_date BETWEEN %s AND %s' in compact_sql
    assert values.count(20260528) == 4
    assert values.count(['%cs.LG%']) == 2


def test_arxiv_hybrid_search_without_filters_keeps_original_candidate_shape():
    generated_sql, values = sql.build_hybrid_search_arxiv_sql(
        table_name='commons.data_arxiv',
        vector_column='vector',
        bm25_index_name='commons.data_arxiv__title_abstract__bm25_idx',
        bm25_fields=['title', 'abstract'],
        bm25_field_weights=[2.0, 1.0],
        vector_candidate_k=300,
        bm25_candidate_k=300,
        hybrid_vector_component_sql='0.0::double precision',
        hybrid_bm25_component_sql='0.0::double precision',
        vector_only_sim_sql='0.0::double precision',
        vector_only_component_sql='0.0::double precision',
        semantic_score_max=1.0,
        semantic_weight=0.9,
        recency_weight=0.1,
        recency_window_days=365,
        vector='[0,0,0]',
        keywords=['cuda optimization'],
        categories=[],
        organizations=[],
        date_range_start=0,
        date_range_end=99999999,
        min_date_range=0,
        max_date_range=99999999,
        final_k=20,
    )

    assert 'filter_candidates AS MATERIALIZED' not in generated_sql
    assert 'SELECT id FROM filter_candidates' not in generated_sql
    assert values == (
        'cuda optimization',
        ['title', 'abstract'],
        [2.0, 1.0],
        300,
        300,
        20,
        '[0,0,0]',
    )


def test_arxiv_bm25_only_search_supplements_hard_filter_candidates():
    generated_sql, values = sql.build_hybrid_search_arxiv_sql(
        table_name='commons.data_arxiv',
        vector_column='vector',
        bm25_index_name='commons.data_arxiv__title_abstract__bm25_idx',
        bm25_fields=['title', 'abstract'],
        bm25_field_weights=[2.0, 1.0],
        vector_candidate_k=300,
        bm25_candidate_k=300,
        hybrid_vector_component_sql='0.0::double precision',
        hybrid_bm25_component_sql='0.0::double precision',
        vector_only_sim_sql='0.0::double precision',
        vector_only_component_sql='0.0::double precision',
        semantic_score_max=1.0,
        semantic_weight=0.9,
        recency_weight=0.1,
        recency_window_days=365,
        vector=None,
        keywords=['arxiv papers'],
        categories=['cs.LG'],
        organizations=[],
        date_range_start=20260528,
        date_range_end=20260528,
        min_date_range=0,
        max_date_range=99999999,
        final_k=20,
    )
    compact_sql = ' '.join(generated_sql.split())

    assert 'filter_candidates AS MATERIALIZED' in generated_sql
    assert 'candidate_pool AS' in generated_sql
    assert 'LEFT JOIN bm25_candidates AS candidates' in generated_sql
    assert 'arxiv.publish_date BETWEEN %s AND %s' in compact_sql
    assert values == (
        'arxiv papers',
        ['title', 'abstract'],
        [2.0, 1.0],
        300,
        20,
        20260528,
        20260528,
        ['%cs.LG%'],
        20260528,
        20260528,
        ['%cs.LG%'],
    )


def test_arxiv_vector_only_search_supplements_hard_filter_candidates():
    generated_sql, values = sql.build_hybrid_search_arxiv_sql(
        table_name='commons.data_arxiv',
        vector_column='vector',
        bm25_index_name='commons.data_arxiv__title_abstract__bm25_idx',
        bm25_fields=['title', 'abstract'],
        bm25_field_weights=[2.0, 1.0],
        vector_candidate_k=300,
        bm25_candidate_k=300,
        hybrid_vector_component_sql='0.0::double precision',
        hybrid_bm25_component_sql='0.0::double precision',
        vector_only_sim_sql='0.0::double precision',
        vector_only_component_sql='0.0::double precision',
        semantic_score_max=1.0,
        semantic_weight=0.9,
        recency_weight=0.1,
        recency_window_days=365,
        vector='[0,0,0]',
        keywords=[],
        categories=['cs.LG'],
        organizations=[],
        date_range_start=20260528,
        date_range_end=20260528,
        min_date_range=0,
        max_date_range=99999999,
        final_k=20,
    )
    compact_sql = ' '.join(generated_sql.split())

    assert 'filter_candidates AS MATERIALIZED' in generated_sql
    assert 'candidate_pool AS' in generated_sql
    assert 'LEFT JOIN vector_candidates AS candidates' in generated_sql
    assert 'arxiv.publish_date BETWEEN %s AND %s' in compact_sql
    assert values == (
        300,
        20,
        '[0,0,0]',
        20260528,
        20260528,
        ['%cs.LG%'],
        20260528,
        20260528,
        ['%cs.LG%'],
    )


def test_pubmed_hybrid_search_supplements_hard_filter_candidates():
    generated_sql, values = sql.build_hybrid_search_pubmed_sql(
        table_name='commons.data_pubmed',
        vector_column='vector',
        bm25_index_name='commons.data_pubmed__title_abstract__bm25_idx',
        bm25_fields=['title', 'abstract'],
        bm25_field_weights=[2.0, 1.0],
        vector_candidate_k=300,
        bm25_candidate_k=300,
        hybrid_vector_component_sql='0.0::double precision',
        hybrid_bm25_component_sql='0.0::double precision',
        vector_only_sim_sql='0.0::double precision',
        vector_only_component_sql='0.0::double precision',
        semantic_score_max=1.0,
        semantic_weight=0.9,
        recency_weight=0.1,
        recency_window_days=365,
        publish_date_year_sql=lambda expr: f'({expr} / 10000)',
        publish_date_month_sql=lambda expr: f'(({expr} / 100) % 100)',
        publish_date_day_sql=lambda expr: f'({expr} % 100)',
        publish_date_start_sql=lambda expr: expr,
        publish_date_end_sql=lambda expr: expr,
        vector='[0,0,0]',
        keywords=['pubmed articles'],
        categories=['Research Article'],
        journals=[],
        date_range_start=20260528,
        date_range_end=20260528,
        date_range_start_precision='day',
        date_range_end_precision='day',
        final_k=20,
    )
    compact_sql = ' '.join(generated_sql.split())

    assert 'filter_candidates AS MATERIALIZED' in generated_sql
    assert 'SELECT id FROM filter_candidates' in generated_sql
    assert 'candidate_pool AS MATERIALIZED' in generated_sql
    assert 'art.publish_date BETWEEN %s AND %s' in compact_sql
    assert values.count(20260528) == 4
    assert values.count(['%Research Article%']) == 2


def test_pubmed_month_filter_keeps_partial_date_overlap_semantics():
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

    assert 'art.publish_date BETWEEN %s AND %s' not in filter_sql
    assert 'end(art.publish_date) >= %s' in filter_sql
    assert 'start(art.publish_date) <= %s' in filter_sql
    assert 'day(art.publish_date) <> 0' not in filter_sql
    assert values == [date(2026, 5, 1), date(2026, 5, 31)]


def test_pubmed_hybrid_search_without_filters_keeps_original_candidate_shape():
    generated_sql, values = sql.build_hybrid_search_pubmed_sql(
        table_name='commons.data_pubmed',
        vector_column='vector',
        bm25_index_name='commons.data_pubmed__title_abstract__bm25_idx',
        bm25_fields=['title', 'abstract'],
        bm25_field_weights=[2.0, 1.0],
        vector_candidate_k=300,
        bm25_candidate_k=300,
        hybrid_vector_component_sql='0.0::double precision',
        hybrid_bm25_component_sql='0.0::double precision',
        vector_only_sim_sql='0.0::double precision',
        vector_only_component_sql='0.0::double precision',
        semantic_score_max=1.0,
        semantic_weight=0.9,
        recency_weight=0.1,
        recency_window_days=365,
        publish_date_year_sql=lambda expr: f'({expr} / 10000)',
        publish_date_month_sql=lambda expr: f'(({expr} / 100) % 100)',
        publish_date_day_sql=lambda expr: f'({expr} % 100)',
        publish_date_start_sql=lambda expr: expr,
        publish_date_end_sql=lambda expr: expr,
        vector='[0,0,0]',
        keywords=['microglial cell inflammation'],
        categories=[],
        journals=[],
        date_range_start=0,
        date_range_end=0,
        date_range_start_precision=None,
        date_range_end_precision=None,
        final_k=20,
    )

    assert 'filter_candidates AS MATERIALIZED' not in generated_sql
    assert 'SELECT id FROM filter_candidates' not in generated_sql
    assert values == (
        'microglial cell inflammation',
        ['title', 'abstract'],
        [2.0, 1.0],
        300,
        300,
        20,
        '[0,0,0]',
    )


def test_pubmed_bm25_only_search_supplements_hard_filter_candidates():
    generated_sql, values = sql.build_hybrid_search_pubmed_sql(
        table_name='commons.data_pubmed',
        vector_column='vector',
        bm25_index_name='commons.data_pubmed__title_abstract__bm25_idx',
        bm25_fields=['title', 'abstract'],
        bm25_field_weights=[2.0, 1.0],
        vector_candidate_k=300,
        bm25_candidate_k=300,
        hybrid_vector_component_sql='0.0::double precision',
        hybrid_bm25_component_sql='0.0::double precision',
        vector_only_sim_sql='0.0::double precision',
        vector_only_component_sql='0.0::double precision',
        semantic_score_max=1.0,
        semantic_weight=0.9,
        recency_weight=0.1,
        recency_window_days=365,
        publish_date_year_sql=lambda expr: f'({expr} / 10000)',
        publish_date_month_sql=lambda expr: f'(({expr} / 100) % 100)',
        publish_date_day_sql=lambda expr: f'({expr} % 100)',
        publish_date_start_sql=lambda expr: expr,
        publish_date_end_sql=lambda expr: expr,
        vector=None,
        keywords=['pubmed articles'],
        categories=[],
        journals=[],
        date_range_start=20260528,
        date_range_end=20260528,
        date_range_start_precision='day',
        date_range_end_precision='day',
        final_k=20,
    )
    compact_sql = ' '.join(generated_sql.split())

    assert 'filter_candidates AS MATERIALIZED' in generated_sql
    assert 'candidate_pool AS MATERIALIZED' in generated_sql
    assert 'LEFT JOIN bm25_candidates AS candidates' in generated_sql
    assert 'art.publish_date BETWEEN %s AND %s' in compact_sql
    assert values == (
        'pubmed articles',
        ['title', 'abstract'],
        [2.0, 1.0],
        300,
        20,
        20260528,
        20260528,
        20260528,
        20260528,
    )


def test_pubmed_vector_only_search_supplements_hard_filter_candidates():
    generated_sql, values = sql.build_hybrid_search_pubmed_sql(
        table_name='commons.data_pubmed',
        vector_column='vector',
        bm25_index_name='commons.data_pubmed__title_abstract__bm25_idx',
        bm25_fields=['title', 'abstract'],
        bm25_field_weights=[2.0, 1.0],
        vector_candidate_k=300,
        bm25_candidate_k=300,
        hybrid_vector_component_sql='0.0::double precision',
        hybrid_bm25_component_sql='0.0::double precision',
        vector_only_sim_sql='0.0::double precision',
        vector_only_component_sql='0.0::double precision',
        semantic_score_max=1.0,
        semantic_weight=0.9,
        recency_weight=0.1,
        recency_window_days=365,
        publish_date_year_sql=lambda expr: f'({expr} / 10000)',
        publish_date_month_sql=lambda expr: f'(({expr} / 100) % 100)',
        publish_date_day_sql=lambda expr: f'({expr} % 100)',
        publish_date_start_sql=lambda expr: expr,
        publish_date_end_sql=lambda expr: expr,
        vector='[0,0,0]',
        keywords=[],
        categories=[],
        journals=[],
        date_range_start=20260528,
        date_range_end=20260528,
        date_range_start_precision='day',
        date_range_end_precision='day',
        final_k=20,
    )
    compact_sql = ' '.join(generated_sql.split())

    assert 'filter_candidates AS MATERIALIZED' in generated_sql
    assert 'candidate_pool AS MATERIALIZED' in generated_sql
    assert 'LEFT JOIN vector_candidates AS candidates' in generated_sql
    assert 'art.publish_date BETWEEN %s AND %s' in compact_sql
    assert values == (
        300,
        20,
        '[0,0,0]',
        20260528,
        20260528,
        20260528,
        20260528,
    )


def _build_policy_search_sql(
    *,
    vector='[0,0,0]',
    keywords=None,
):
    return sql.build_hybrid_search_policy_sql(
        doc_table='commons.data_policy_ca',
        chunk_table='commons.data_policy_ca_chunks',
        chunk_doc_id_column='doc_id',
        jurisdiction_table='commons.data_policy_jurisdiction',
        issuing_body_table='commons.data_policy_issuing_body',
        source_table='commons.data_policy_source',
        doc_bm25_index='commons.data_policy_ca__title_description__bm25_idx',
        bm25_fields=['title', 'description'],
        bm25_field_weights=[2.0, 1.0],
        vector_chunk_candidate_k=200,
        bm25_candidate_k=200,
        hybrid_vector_component_sql='0.5::double precision',
        hybrid_bm25_component_sql='0.4::double precision',
        vector_only_sim_sql='0.7::double precision',
        vector_only_component_sql='0.6::double precision',
        published_at_sql='d.publish_date',
        document_prior_penalty_sql='0.0::double precision',
        vector=vector,
        keywords=keywords if keywords is not None else ['water rights'],
        final_k=20,
    )


def test_policy_hybrid_search_has_no_late_hard_filter_supplement():
    generated_sql, values = _build_policy_search_sql()

    assert 'filter_candidates AS MATERIALIZED' not in generated_sql
    assert 'vector_chunk_candidates AS' in generated_sql
    assert 'bm25_candidates AS' in generated_sql
    assert 'candidate_pool AS' in generated_sql
    assert values == (
        'water rights',
        ['title', 'description'],
        [2.0, 1.0],
        200,
        200,
        20,
        '[0,0,0]',
    )


def test_policy_bm25_only_search_keeps_document_candidate_shape():
    generated_sql, values = _build_policy_search_sql(
        vector=None,
        keywords=['water rights'],
    )

    assert 'filter_candidates AS MATERIALIZED' not in generated_sql
    assert 'bm25_candidates AS' in generated_sql
    assert 'vector_chunk_candidates AS' not in generated_sql
    assert 'filtered_docs AS' in generated_sql
    assert values == (
        'water rights',
        ['title', 'description'],
        [2.0, 1.0],
        200,
        20,
    )


def test_policy_vector_only_search_keeps_chunk_candidate_shape():
    generated_sql, values = _build_policy_search_sql(
        vector='[0,0,0]',
        keywords=[],
    )

    assert 'filter_candidates AS MATERIALIZED' not in generated_sql
    assert 'vector_chunk_candidates AS' in generated_sql
    assert 'bm25_candidates AS' not in generated_sql
    assert 'vector_doc_scores AS' in generated_sql
    assert values == (
        200,
        20,
        '[0,0,0]',
    )
