from pathlib import Path

from lib.sql import (
    build_api_key_storage_statements,
    build_get_chunk_readiness_stats_sql,
    build_github_repo_storage_statements,
    build_markdown_priority_queue_storage_statements,
    build_replace_document_chunks_sql,
    build_sys_chunks_storage_statements,
    build_upstream_gate_storage_statements,
    build_usage_storage_statements,
    build_worker_claim_storage_statements,
)


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_upstream_gate_storage_declares_conflict_key():
    statements = build_upstream_gate_storage_statements(
        table_name='commons.sys_locks',
    )
    joined = '\n'.join(statements)

    assert 'ADD COLUMN IF NOT EXISTS last_owner' in joined
    assert 'lock_key TEXT PRIMARY KEY' in joined


def test_markdown_queue_storage_declares_conflict_key():
    statements = build_markdown_priority_queue_storage_statements(
        table_name='commons.sys_md_queue',
    )
    joined = '\n'.join(statements)

    assert 'unified_id TEXT PRIMARY KEY' in joined


def test_worker_claim_storage_declares_conflict_key():
    statements = build_worker_claim_storage_statements(
        table_name='commons.sys_worker_claims',
    )
    joined = '\n'.join(statements)

    assert 'task_key TEXT PRIMARY KEY' in joined


def test_github_storage_declares_final_upsert_constraints():
    statements = build_github_repo_storage_statements(
        repo_table_name='commons.data_github_repo',
        document_table_name='commons.data_github_doc',
    )
    joined = '\n'.join(statements)

    assert 'UNIQUE (owner, repo, branch)' in joined
    assert 'UNIQUE (repo_id, path)' in joined


def test_usage_storage_declares_conflict_keys():
    statements = build_usage_storage_statements(
        usage_table='commons.user_usage',
        limits_table='commons.user_usage_limits',
    )
    joined = '\n'.join(statements)

    assert 'PRIMARY KEY (user_sub, period_start)' in joined
    assert 'user_sub text PRIMARY KEY' in joined


def test_api_key_storage_declares_conflict_keys():
    statements = build_api_key_storage_statements(
        table_name='commons.user_keys',
    )
    joined = '\n'.join(statements)

    assert 'id uuid PRIMARY KEY DEFAULT gen_random_uuid()' in joined
    assert 'CONSTRAINT user_keys_key_prefix_key UNIQUE (key_prefix)' in joined


def test_chunk_readiness_stats_casts_nullable_hash_parameter():
    sql = build_get_chunk_readiness_stats_sql(
        table_name='commons.sys_chunks',
    )

    assert '%s::text IS NULL' in sql
    assert 'content_hash = %s::text' in sql
    assert 'chunk_policy_id = %s::text' not in sql
    assert 'document_id = %s::text' in sql


def test_chunk_readiness_stats_can_filter_chunk_policy():
    sql = build_get_chunk_readiness_stats_sql(
        table_name='commons.sys_chunks',
        include_chunk_policy_id=True,
    )

    assert 'content_hash = %s::text' in sql
    assert 'chunk_policy_id = %s::text' in sql
    assert 'document_id = %s::text' in sql


def test_sys_chunks_runtime_storage_does_not_apply_hash_or_policy_migration():
    statements = build_sys_chunks_storage_statements(
        table_name='commons.sys_chunks',
    )
    joined = '\n'.join(statements)

    assert 'content_hash TEXT NOT NULL DEFAULT' in joined
    assert 'chunk_policy_id TEXT NOT NULL DEFAULT' in joined
    assert 'ADD COLUMN IF NOT EXISTS content_hash' not in joined
    assert 'ADD COLUMN IF NOT EXISTS chunk_policy_id' not in joined
    assert 'sys_chunks__document_id_content_hash__idx' not in joined


def test_sys_chunks_bootstrap_does_not_add_policy_specific_index():
    sql = (
        REPO_ROOT / 'scripts' / 'bootstrap_commons_indexes.sql'
    ).read_text(encoding='utf-8')

    assert 'sys_chunks__document_id_content_hash__idx' in sql
    assert 'sys_chunks__document_id_content_hash_policy__idx' not in sql


def test_replace_document_chunks_sql_is_single_atomic_statement():
    sql = build_replace_document_chunks_sql(
        table_name='commons.sys_chunks',
        chunk_count=2,
    )

    assert 'WITH deleted AS' in sql
    assert 'DELETE FROM commons.sys_chunks' in sql
    assert 'INSERT INTO commons.sys_chunks' in sql
    assert sql.count('quantize_to_rabitq8') == 2
    assert 'ON CONFLICT (document_id, chunk_id)' in sql
    assert 'chunk_policy_id' not in sql


def test_replace_document_chunks_sql_can_write_chunk_policy():
    sql = build_replace_document_chunks_sql(
        table_name='commons.sys_chunks',
        chunk_count=2,
        include_chunk_policy_id=True,
    )

    assert 'chunk_policy_id' in sql
    assert sql.count('quantize_to_rabitq8') == 2
