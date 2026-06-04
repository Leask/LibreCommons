from lib.sql import (
    build_api_key_storage_statements,
    build_get_chunk_readiness_stats_sql,
    build_github_repo_storage_statements,
    build_markdown_priority_queue_storage_statements,
    build_upstream_gate_storage_statements,
    build_usage_storage_statements,
    build_worker_claim_storage_statements,
)


def test_upstream_gate_storage_repairs_existing_table_conflict_key():
    statements = build_upstream_gate_storage_statements(
        table_name='commons.sys_locks',
    )
    joined = '\n'.join(statements)

    assert 'ADD COLUMN IF NOT EXISTS last_owner' in joined
    assert 'ADD CONSTRAINT sys_locks_pkey PRIMARY KEY (lock_key)' in joined


def test_markdown_queue_storage_repairs_existing_table_conflict_key():
    statements = build_markdown_priority_queue_storage_statements(
        table_name='commons.sys_md_queue',
    )
    joined = '\n'.join(statements)

    assert 'ADD CONSTRAINT sys_md_queue_pkey PRIMARY KEY' in joined
    assert '(unified_id)' in joined


def test_worker_claim_storage_repairs_existing_table_conflict_key():
    statements = build_worker_claim_storage_statements(
        table_name='commons.sys_worker_claims',
    )
    joined = '\n'.join(statements)

    assert 'ADD CONSTRAINT sys_worker_claims_pkey PRIMARY KEY' in joined
    assert '(task_key)' in joined


def test_github_storage_repairs_existing_table_upsert_indexes():
    statements = build_github_repo_storage_statements(
        repo_table_name='commons.data_github_repo',
        document_table_name='commons.data_github_doc',
    )
    joined = '\n'.join(statements)

    assert 'data_github_repo_owner_repo_branch_key' in joined
    assert 'ON commons.data_github_repo (owner, repo, branch)' in joined
    assert 'data_github_doc_repo_id_path_key' in joined
    assert 'ON commons.data_github_doc (repo_id, path)' in joined


def test_usage_storage_repairs_existing_table_conflict_keys():
    statements = build_usage_storage_statements(
        usage_table='commons.user_usage',
        limits_table='commons.user_usage_limits',
    )
    joined = '\n'.join(statements)

    assert 'ADD CONSTRAINT user_usage_pkey' in joined
    assert 'PRIMARY KEY (user_sub, period_start)' in joined
    assert 'ADD CONSTRAINT user_usage_limits_pkey' in joined
    assert 'PRIMARY KEY (user_sub)' in joined


def test_api_key_storage_repairs_existing_table_keys():
    statements = build_api_key_storage_statements(
        table_name='commons.user_keys',
    )
    joined = '\n'.join(statements)

    assert 'ADD CONSTRAINT user_keys_pkey PRIMARY KEY (id)' in joined
    assert 'CREATE UNIQUE INDEX IF NOT EXISTS user_keys_key_prefix_key' in joined


def test_chunk_readiness_stats_casts_nullable_hash_parameter():
    sql = build_get_chunk_readiness_stats_sql(
        table_name='commons.sys_chunks',
    )

    assert '%s::text IS NULL' in sql
    assert 'content_hash = %s::text' in sql
    assert 'document_id = %s::text' in sql
