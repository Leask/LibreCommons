# Database Migration Log

This document records database migrations that require manual execution,
validation, or production replay outside the normal application deploy flow.

Each entry should include:
- objective
- affected schemas/tables/indexes
- execution strategy
- validation steps
- rollback or cleanup notes

## 2026-04-08: arXiv Unified Vector Migration

### Objective

Collapse arXiv paper vectors into a single main-table vector stored on
`public.ts_arxiv.vector`.

The target state is:
- one paper-level vector per arXiv paper
- runtime query code reads only from `public.ts_arxiv.vector`
- future preprocessing writes only the main-table vector
- the old split vector tables remain available only for rollback/audit until
  explicitly removed

### Code Changes

The runtime and preprocessing changes were made in:
- `services/api/lib/_arxiv.py`
- `workflows/preprocess/preprocess.py`
- `bin/query_arxiv.py`
- `services/api/scripts/verify_embeddings.py`
- `lib/psql.py`

The effective behavior is:
- prefer the existing abstract vector
- fall back to the introduction vector when abstract vector is missing
- future embedding text is built from `abstract + introduction`

### Database Objects

Primary live table:
- `public.ts_arxiv`

Old split-vector sources retained for rollback:
- `public.ts_arxiv_embed_abstract_srv`
- `public.ts_arxiv_embed_section_text_srv`
- `public.ts_arxiv_vector_split_old`

New or rebuilt indexes:
- `public.ts_arxiv_vector_index`
- `public.ts_arxiv_title_index_bm25`
- `public.ts_arxiv_abstract_index_bm25`

### Execution Strategy

Direct in-place backfill with:
- `UPDATE public.ts_arxiv SET vector = ...`

was not reliable in this environment for `halfvec(256)`. Repeated attempts
failed with:

`cannot fetch toast data without an active snapshot`

The migration therefore used a rebuild-and-swap strategy:

1. Create `public.ts_arxiv_unified_tmp` using `LIKE public.ts_arxiv`.
2. Bulk insert all rows from `public.ts_arxiv`.
3. Populate the unified vector with:
   - abstract vector first
   - introduction vector second
4. Rename the old live table to `public.ts_arxiv_vector_split_old`.
5. Rename `public.ts_arxiv_unified_tmp` to `public.ts_arxiv`.
6. Rename old indexes/constraints out of the way.
7. Recreate live constraints and indexes on the new table.
8. Run `ANALYZE public.ts_arxiv`.

Reference migration script:
- `scripts/migrate_arxiv_unified_vector.sql`

### Index Parameters

The new unified vector index intentionally matches the old split-vector index
parameters:
- access method: `vchordrq`
- operator class: `halfvec_l2_ops`
- `residual_quantization = true`
- `[build.internal]`
- `lists = [6500]`
- `build_threads = 4`
- `spherical_centroids = false`

The `psql_bm25s` title and abstract indexes also preserve the existing token
normalization strategy:
- lowercase = true
- stem_english = false
- fold_diacritics = true

### Local Validation

Local database checks after cutover:
- total rows in `public.ts_arxiv`: `2,829,093`
- rows with non-null `vector`: `2,702,208`
- rows with null `vector`: `126,885`
- `public.ts_arxiv_vector_index` exists
- nearest-neighbor query uses `ts_arxiv_vector_index`
- runtime code no longer directly references:
  - `ts_arxiv_embed_abstract_srv`
  - `ts_arxiv_embed_section_text_srv`

### Production Replay Notes

When replaying this migration in production:
- do not use the old in-place `UPDATE` approach
- use the rebuild-and-swap strategy directly
- validate:
  - total row count
  - non-null vector count
  - presence of `ts_arxiv_vector_index`
  - nearest-neighbor query on `public.ts_arxiv.vector`
  - query/meta/markdown smoke tests after deployment

### Cleanup Deferred

The following objects are intentionally retained for now:
- `public.ts_arxiv_vector_split_old`
- `public.ts_arxiv_embed_abstract_srv`
- `public.ts_arxiv_embed_section_text_srv`

They can be removed after integration and production validation are complete.
