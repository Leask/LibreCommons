from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SCHEMA = (ROOT / 'scripts' / 'bootstrap_commons_schema.sql').read_text()
INDEXES = (ROOT / 'scripts' / 'bootstrap_commons_indexes.sql').read_text()
MIGRATION = (
    ROOT / 'scripts' / 'prepare_commons_ii42_scope_indexes.sql'
).read_text()
FILTER_SCHEMA = (
    ROOT / 'scripts' / 'prepare_commons_ii42_filter_schema.sql'
).read_text()


def test_bootstrap_installs_ii42():
    assert 'CREATE EXTENSION IF NOT EXISTS ii42;' in SCHEMA
    assert 'CREATE EXTENSION IF NOT EXISTS psql_bm25s;' not in SCHEMA


def test_pubmed_exposes_normalized_partial_date_bounds():
    assert 'publish_date_start_bound integer GENERATED ALWAYS AS' in SCHEMA
    assert 'publish_date_end_bound integer GENERATED ALWAYS AS' in SCHEMA
    assert 'publish_date_has_day boolean GENERATED ALWAYS AS' in SCHEMA
    assert 'data_pubmed__publish_date_start_bound__idx' in INDEXES
    assert 'data_pubmed__publish_date_end_bound__idx' in INDEXES


def test_live_filter_schema_is_independent_from_ii42_rebuilds():
    assert FILTER_SCHEMA.count('ALTER TABLE commons.data_pubmed') == 1
    assert 'publish_date_start_bound integer' in FILTER_SCHEMA
    assert 'publish_date_end_bound integer' in FILTER_SCHEMA
    assert 'publish_date_has_day boolean' in FILTER_SCHEMA
    assert 'CREATE INDEX CONCURRENTLY IF NOT EXISTS' in FILTER_SCHEMA
    assert 'USING ii42' not in FILTER_SCHEMA
    assert 'ALTER INDEX' not in FILTER_SCHEMA
    assert 'DROP INDEX' not in FILTER_SCHEMA
    assert "SET lock_timeout = '5s'" in FILTER_SCHEMA


def test_search_indexes_use_ii42_scope_columns():
    assert 'USING psql_bm25s' not in INDEXES
    assert (
        'USING ii42 (title, abstract) INCLUDE '
        '(publish_date, categories, organizations)'
    ) in INDEXES
    assert (
        'USING ii42 (content) INCLUDE (policy_ca_doc_id)'
    ) in INDEXES
    assert 'USING ii42 (content) INCLUDE (document_id)' in INDEXES
    assert 'publish_date_start_bound' in INDEXES
    assert 'publish_date_end_bound' in INDEXES
    assert 'publish_date_has_day' in INDEXES


def test_live_migration_prepares_candidates_without_automatic_swap():
    assert '\\ir prepare_commons_ii42_filter_schema.sql' in MIGRATION
    assert 'CREATE INDEX CONCURRENTLY IF NOT EXISTS' in MIGRATION
    assert 'ii42_scope_v2_next_idx' in MIGRATION
    assert 'ALTER INDEX' not in MIGRATION
    assert 'DROP INDEX' not in MIGRATION
    assert 'INCLUDE (policy_ca_doc_id)' in MIGRATION
    assert 'INCLUDE (policy_tx_doc_id)' in MIGRATION
    assert 'INCLUDE (policy_wa_doc_id)' in MIGRATION
    assert 'INCLUDE (document_id)' in MIGRATION
