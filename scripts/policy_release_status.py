"""Read-only, compact status of the isolated AWS policy release builds."""

import json

import psycopg
from psycopg.rows import dict_row


if __name__ == '__main__':
    with psycopg.connect(dbname='ii_dev', row_factory=dict_row) as conn:
        conn.read_only = True
        conn.execute("SET statement_timeout='30s'")
        progress = conn.execute("""
            SELECT p.relid::regclass::text AS relation,p.phase,p.blocks_done,
                p.blocks_total,a.pid,now()-a.query_start AS elapsed
            FROM pg_stat_progress_create_index p JOIN pg_stat_activity a USING(pid)
        """).fetchall()
        ready = conn.execute("""
            SELECT c.relname,s->>'query_ready' AS query_ready,
                s->>'performance_ready' AS performance_ready,
                s#>>'{generation,delta,semantic_completion,pending}' AS pending
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_am am ON am.oid=c.relam AND am.amname='ii42'
            CROSS JOIN LATERAL ii42_index_status(c.oid) s
            WHERE n.nspname='commons' AND c.relname LIKE 'data_policy_%%r260908_idx'
        """).fetchall()
        replica = conn.execute("""
            SELECT application_name,state,
                pg_wal_lsn_diff(pg_current_wal_lsn(),replay_lsn) AS lag_bytes
            FROM pg_stat_replication
        """).fetchall()
        runtime = conn.execute("""
            SELECT ii42_runtime_service_status() AS status
        """).fetchone()['status']
        runtime = {
            key: runtime[key]
            for key in (
                'queue_depth',
                'failures',
                'worker_count_configured',
                'max_supported_batch_size',
                'accelerator_metrics',
            )
        }
        print(
            json.dumps(
                {
                    'builds': progress,
                    'roots': ready,
                    'replicas': replica,
                    'runtime': runtime,
                },
                indent=2,
                default=str,
            )
        )
