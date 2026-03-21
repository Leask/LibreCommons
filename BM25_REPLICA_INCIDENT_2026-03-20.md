# BM25 Replica Incident Summary

Date: 2026-03-20

## Scope

This note documents the production instability affecting `policy_ca`
queries in `services/api`, the database investigation across `main`,
`s1`, and `s2`, and the hotfix applied in the API service.

## Symptoms

- `policy_ca` requests could intermittently return `500`.
- The same request could succeed on a later retry.
- Errors looked like:

```text
psycopg.errors.DataCorrupted:
could not read blocks 0..0 in file "base/16389/97360626":
read only 0 of 8192 bytes
```

## Database Topology

- `main`: `34.74.104.129`
- `s1`: `35.196.17.98`
- `s2`: `34.26.57.251`

`s1` and `s2` are physical streaming replicas of `main`.

## What Was Verified

### 1. Table data replication was healthy

The `policy_ca` tables were checked on all three nodes and the row counts
matched for the API-relevant tables, including:

- `sage_us_ca.doc_work`
- `sage_us_ca.doc_version`
- `sage_us_ca.doc_text`
- `sage_us_ca.chunk`
- `sage_us_ca.embedding`

This means the issue was not "main imported the data but replicas did not".

### 2. PostgreSQL replication status was healthy

On `main`, `pg_stat_replication` showed both replicas in `streaming`
state and fully caught up.

### 3. The failing object was a ParadeDB BM25 index

The failing relfilenode mapped to:

- relation: `sage_us_ca.chunk_bm25_idx`
- access method: `bm25`

On `main`, that index had a normal size and BM25 queries worked.

On `s1` and `s2`:

- `pg_relation_size('sage_us_ca.chunk_bm25_idx') = 0`
- BM25 queries failed with the short-read corruption error

## Reindex Result

`REINDEX INDEX CONCURRENTLY sage_us_ca.chunk_bm25_idx;` was executed on
`main`.

Results:

- `main` rebuilt the index successfully
- replication LSNs still caught up on `s1` and `s2`
- `s1` and `s2` still had a zero-byte BM25 index file
- BM25 queries on `s1` and `s2` still failed

## Root Cause

This behavior matches ParadeDB Community's documented limitations:

- BM25 indexes are not supported under physical/WAL replication
- in a primary/replica topology, BM25 is only available on the primary

Relevant official documentation:

- <https://docs.paradedb.com/welcome/guarantees>
- <https://docs.paradedb.com/deploy/enterprise>
- <https://docs.paradedb.com/welcome/limitations>

## Operational Impact

`services/api/lib/db.py` routes `access_mode='read'` queries to a random
read pool node. As a result, BM25-backed requests could:

- succeed when routed to `main`
- fail when routed to `s1` or `s2`

This explains the intermittent production behavior.

## Hotfix Applied

The API service now has a temporary primary-only read hotfix.

Routing rule:

- all read queries are currently routed to the first configured database
  node, which is the primary node
- BM25 SQL is still explicitly identified via:
  - `@@@`
  - `paradedb.score(...)`

Implementation note:

- the read pool is temporarily pinned to `POSTGRES_NODES[0]`
- after the replicas are rebuilt and validated, read-pool routing can be
  restored by changing that selection logic back to multiple read nodes

## Remaining Considerations

- This is a stability hotfix, not a long-term HA solution for BM25.
- If the service must support BM25 search on replicas, the current
  topology needs to change.

Long-term options:

1. Keep ParadeDB Community and serve BM25 only from `main`
2. Move search nodes to a logical-replication design and build BM25
   indexes locally on each search node
3. Use ParadeDB Enterprise for supported physical replication / HA
