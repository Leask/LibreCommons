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
- `api/lib/_arxiv.py`
- `workflows/preprocess/preprocess.py`
- `bin/query_arxiv.py`
- `api/scripts/verify_embeddings.py`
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

## 2026-04-08: PubMed Unified Vector Migration

### Objective

Collapse PubMed article vectors into a single main-table vector stored on
`pubmed.ts_pubmed_articles.vector`.

The target state is:
- one paper-level vector per PubMed article
- runtime query code reads only from `pubmed.ts_pubmed_articles.vector`
- future preprocessing writes only the main-table vector
- the old split vector tables remain available only for rollback/audit until
  explicitly removed

### Code Changes

The runtime and preprocessing changes were made in:
- `lib/pubmed.py`
- `hamster/postprocess.py`

The effective behavior is:
- prefer the existing abstract vector
- fall back to the introduction vector when abstract vector is missing
- runtime retrieval prefers the main-table vector and can temporarily fall
  back to the old split vector tables while the backfill is in progress
- PubMed preprocessing still writes the legacy split-vector tables because
  direct writes to `pubmed.ts_pubmed_articles.vector` currently fail on the
  existing live table
- external query parameters remain unchanged:
  - `abstract_vector_weight`
  - `introduction_vector_weight`
- internally, the two vector weights are combined into a single paper-level
  vector score

### Database Objects

Primary live table:
- `pubmed.ts_pubmed_articles`

Old split-vector sources retained for rollback:
- `pubmed.ts_pubmed_embed_abstract_srv`
- `pubmed.ts_pubmed_embed_body_sections_srv`

New or rebuilt indexes:
- `pubmed.ts_pubmed_articles_vector_index`

Existing BM25 indexes remain unchanged:
- `pubmed.ts_pubmed_articles_title_bm25_idx`
- `pubmed.ts_pubmed_article_abstracts_bm25_idx`
- `pubmed.ts_pubmed_article_introductions_bm25_idx`

### Execution Strategy

Unlike the arXiv migration, PubMed keeps multiple foreign-key relationships
pointing at `pubmed.ts_pubmed_articles.article_id`, plus materialized-view
dependencies. An in-place strategy was attempted first, but the current
database fails even on single-row updates to the new `halfvec` column with:

`cannot fetch toast data without an active snapshot`

The current execution plan is therefore:

1. Add `vector halfvec(256)` to `pubmed.ts_pubmed_articles`.
2. Keep runtime retrieval compatible by falling back to the legacy split
   vector tables while the main-table migration is pending.
3. Perform a rebuild-and-swap migration for `pubmed.ts_pubmed_articles`,
   rebinding child foreign keys to the rebuilt live table.
4. Rebuild `pubmed.ts_pubmed_articles_vector_index`.
5. Run `ANALYZE pubmed.ts_pubmed_articles`.

Reference migration script:
- `scripts/migrate_pubmed_unified_vector.sql`
- `scripts/migrate_pubmed_unified_vector.py`

### Index Parameters

The new unified vector index intentionally follows the old PubMed abstract
vector index parameters because abstract vectors are the primary backfill
source:
- access method: `vchordrq`
- operator class: `halfvec_l2_ops`
- `residual_quantization = true`
- `[build.internal]`
- `lists = [10000]`
- `build_threads = 4`
- `spherical_centroids = false`

### Local Validation

Current local validation:
- `pubmed.ts_pubmed_articles.vector` exists
- local non-null vector count is still `0`
- vector-only PubMed queries still return results because runtime retrieval
  now falls back to the legacy split-vector tables
- direct updates to `pubmed.ts_pubmed_articles.vector` are not currently
  reliable on the live table

### Production Replay Notes

When replaying this migration in production:
- do not use the current in-place helper or direct `UPDATE ... SET vector`
  approach on the live `pubmed.ts_pubmed_articles` table
- plan a rebuild-and-swap migration that:
  - populates vectors on the rebuilt table before cutover
  - rebinds the child foreign keys that currently reference the old table
  - reviews the dependent materialized views
- validate:
  - total row count in `pubmed.ts_pubmed_articles`
  - non-null vector count
  - presence of `ts_pubmed_articles_vector_index`
  - nearest-neighbor query on `pubmed.ts_pubmed_articles.vector`
  - query/meta/markdown smoke tests after deployment

### Cleanup Deferred

The following objects are intentionally retained for now:
- `pubmed.ts_pubmed_embed_abstract_srv`
- `pubmed.ts_pubmed_embed_body_sections_srv`

They can be removed after integration and production validation are complete.
