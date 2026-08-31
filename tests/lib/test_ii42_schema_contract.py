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
CURRENT_QUERY_CONTRACT_PATHS = (
    ROOT / 'lib' / 'sql.py',
    ROOT / 'api' / 'lifecycle.py',
    ROOT / 'README.md',
    ROOT / 'DATABASE.md',
    ROOT / 'docs' / 'ii42-query-contract.md',
)
PORTABLE_DOC_PATHS = (
    ROOT / 'README.md',
    ROOT / 'DATABASE.md',
    ROOT / 'api' / 'README.md',
)


def test_bootstrap_installs_ii42():
    assert 'CREATE EXTENSION IF NOT EXISTS ii42;' in SCHEMA
    assert 'CREATE EXTENSION IF NOT EXISTS psql_bm25s;' not in SCHEMA
    assert 'CREATE EXTENSION IF NOT EXISTS vector;' not in SCHEMA
    assert 'CREATE EXTENSION IF NOT EXISTS vchord' not in SCHEMA
    assert 'rabitq8' not in SCHEMA


def test_current_contract_does_not_use_retired_ii42_search_api():
    for path in CURRENT_QUERY_CONTRACT_PATHS:
        assert 'ii42_search' not in path.read_text(), path


def test_public_docs_do_not_embed_developer_checkout_paths():
    for path in PORTABLE_DOC_PATHS:
        content = path.read_text()
        assert '/Users/leask/Documents/II/commons-dev' not in content, path


def test_pubmed_exposes_normalized_partial_date_bounds():
    assert 'publish_date_start_bound integer GENERATED ALWAYS AS' in SCHEMA
    assert 'publish_date_end_bound integer GENERATED ALWAYS AS' in SCHEMA
    assert 'publish_date_has_day boolean GENERATED ALWAYS AS' in SCHEMA
    assert 'data_pubmed__publish_date_start_bound__idx' in INDEXES
    assert 'data_pubmed__publish_date_end_bound__idx' in INDEXES


def test_bootstrap_includes_all_policy_state_tables():
    for state in ('ca', 'tx', 'wa'):
        assert f'CREATE TABLE commons.data_policy_{state} (' in SCHEMA
        assert f'CREATE TABLE commons.data_policy_{state}_chunks (' in SCHEMA
        assert (
            f'FOREIGN KEY (policy_{state}_doc_id) '
            f'REFERENCES commons.data_policy_{state}(id) ON DELETE CASCADE'
        ) in INDEXES
    assert 'data_policy_ca_chunks_reordered_exp' not in SCHEMA
    assert 'data_policy_ca_chunks_reordered_exp' not in INDEXES


def test_live_filter_schema_is_independent_from_ii42_rebuilds():
    assert FILTER_SCHEMA.count('ALTER TABLE commons.data_pubmed') == 1
    assert 'publish_date_start_bound integer' in FILTER_SCHEMA
    assert 'publish_date_end_bound integer' in FILTER_SCHEMA
    assert 'publish_date_has_day boolean' in FILTER_SCHEMA
    assert 'GENERATED ALWAYS AS' in FILTER_SCHEMA
    assert 'attgenerated <> ' in FILTER_SCHEMA
    assert 'non-generated filter columns' in FILTER_SCHEMA
    assert 'set_data_pubmed_publish_date_bounds' not in FILTER_SCHEMA
    assert 'CREATE INDEX CONCURRENTLY IF NOT EXISTS' in FILTER_SCHEMA
    assert 'USING ii42' not in FILTER_SCHEMA
    assert 'ALTER INDEX' not in FILTER_SCHEMA
    assert 'DROP INDEX' not in FILTER_SCHEMA
    assert "SET lock_timeout = '5s'" in FILTER_SCHEMA


def test_search_indexes_preserve_current_ii42_contract():
    assert 'USING psql_bm25s' not in INDEXES
    assert 'runtime_precision=fp16' in INDEXES
    for preload in (
        "auto_preload='20'",
        "auto_preload='30'",
        "auto_preload='40'",
        "auto_preload='50'",
        "auto_preload='80'",
        "auto_preload='90'",
        "auto_preload='100'",
    ):
        assert preload in INDEXES
    assert 'semantic_impact_precision=' in INDEXES
    assert 'semantic_alpha_mass=0.50' in INDEXES
    assert (
        'USING ii42 (title, abstract) '
        'INCLUDE (publish_date, categories, organizations)'
    ) in INDEXES
    assert (
        'INCLUDE (publish_date, publish_date_start_bound, '
        'publish_date_end_bound, publish_date_has_day, categories, '
        'journal_title, nlm_ta)'
    ) in INDEXES
    assert 'USING ii42 (content) INCLUDE (document_id)' in INDEXES
    assert (
        'data_policy_tx__title_description__field_aware_bm25_idx'
    ) in INDEXES
    assert (
        'data_policy_wa__title_description__field_aware_bm25_idx'
    ) in INDEXES
    assert 'publish_date_start_bound' in INDEXES
    assert 'publish_date_end_bound' in INDEXES
    assert 'publish_date_has_day boolean GENERATED ALWAYS AS' in SCHEMA


def test_live_migration_prepares_candidates_without_automatic_swap():
    assert '\\ir prepare_commons_ii42_filter_schema.sql' in MIGRATION
    assert 'CREATE INDEX CONCURRENTLY IF NOT EXISTS' in MIGRATION
    assert 'ii42_candidate_idx' in MIGRATION
    assert 'scope_v2' not in MIGRATION
    assert 'next_idx' not in MIGRATION
    assert 'ALTER INDEX' not in MIGRATION
    assert 'DROP INDEX' not in MIGRATION
    assert (
        'data_policy_ca__title_description__ii42_candidate_idx'
    ) in MIGRATION
    assert (
        'data_policy_tx__title_description__ii42_candidate_idx'
    ) in MIGRATION
    assert (
        'data_policy_wa__title_description__ii42_candidate_idx'
    ) in MIGRATION
    assert 'INCLUDE (policy_ca_doc_id)' in MIGRATION
    assert 'INCLUDE (policy_tx_doc_id)' in MIGRATION
    assert 'INCLUDE (policy_wa_doc_id)' in MIGRATION
    assert 'INCLUDE (document_id)' in MIGRATION
    assert "auto_preload='90'" in MIGRATION
    assert "semantic_impact_precision='u8'" in MIGRATION
    assert 'semantic_alpha_mass=0.50' in MIGRATION
