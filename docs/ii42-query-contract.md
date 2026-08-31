# II42 Query Contract

Commons uses II42 as its only ranked retrieval engine. API and worker
processes do not encode query vectors, maintain VectorChord indexes, or merge
results from a second search lifecycle.

## Request matrix

| Request | II42 path | Required scope metadata |
| --- | --- | --- |
| arXiv text search | planner-native field-aware title + abstract | none |
| arXiv date/category/organization filter | structured filtered top-k | `publish_date`, `categories`, `organizations` |
| PubMed text search | planner-native field-aware title + abstract | none |
| PubMed exact-day filter | structured filtered top-k | `publish_date` |
| PubMed partial-date interval | structured filtered top-k | `publish_date_start_bound`, `publish_date_end_bound`, `publish_date_has_day` |
| PubMed category/journal filter | structured filtered top-k | `categories`, `journal_title` |
| Policy search | planner-native document and chunk II42 indexes | none |
| Search inside a system document | SQL-scoped chunk search | `document_id` |
| Search inside a policy document | SQL-scoped chunk search | the corpus-specific policy document ID |

Unfiltered arXiv and PubMed text queries use scalar planner-native
`ii42_query(...)`. Filtered text queries use the structured JSON overload so
II42 computes top-k inside the exact predicate set. This path is intentional:
current category and organization matching is fuzzy, and PubMed partial dates
are interval-overlap predicates. The relevant columns are declared with
`INCLUDE` so a converged current root can resolve them through same-root scope
postings. PostgreSQL remains the exact MVCC resolver when a shape cannot use
those postings. A SQL `WHERE` clause applied after global top-k is not an
acceptable substitute because it changes filtered-top-k semantics.

Filter-only browsing remains ordinary SQL. PubMed browsing uses the generated
integer start/end bounds rather than rebuilding dates for every heap row.

Document-local chunk search is the intentional exception. The application
already owns an exact per-document row set, so it builds a statement-local
`tid[]` scope and calls `ii42_query(..., allowed_tids, ...)` to rank only
inside that document.

## Deployment gate

On an existing database, first run
`scripts/prepare_commons_ii42_filter_schema.sql` during a declared maintenance
window. It installs the generated PubMed bounds and their planner indexes but
does not create or alter an II42 index. Adding stored generated columns may
rewrite an older PubMed table; all three columns share one `ALTER TABLE` so the
operation performs at most one rewrite when they are all missing. If this write
exposes II42 active-L0 pressure, treat it as an II42 maintenance/admission
problem. Do not hide it by moving filtered retrieval to a SQL fallback path.

After that schema gate completes, run
`scripts/prepare_commons_ii42_scope_indexes.sql` to create the II42 candidates.
Candidate names are build-time identities, not versioned product contracts.
The candidates carry scoring fields plus non-scoring `INCLUDE` metadata and
the fp16/U8/A0.50 product profile. The script includes schema preparation
idempotently, but it does not swap or drop production indexes.

For every read node:

1. Verify generated PubMed bounds exist.
2. Verify every production II42 index has the required `INCLUDE` columns,
   reloptions, predicate, and preload priority.
3. Wait for each candidate to be valid, ready, and query-ready.
4. Compare filtered results with the equivalent SQL predicate.
5. Check selective and broad-filter latency.
6. Swap index names in a short transaction.
7. Restart or reload application workers only after all read nodes expose the
   same contract.

Mixed read pools are invalid. Routing the same request between nodes with
different SQL filter columns or II42 roots can alternate between success,
timeout, and a missing-column error.

The PubMed product root is
`commons.data_pubmed__title_abstract__field_aware_bm25_idx`. Application
processes never resolve candidate roots or deployment-specific index aliases.
A candidate must pass the rollout gates and be renamed to the stable product
name before application startup. A missing stable root fails readiness instead
of silently changing retrieval semantics.

Application readiness enforces the cross-environment serving contract: II42
0.2.5, every required `ii42_query(...)` signature with application-role
`EXECUTE`, valid/ready/query-ready roots, scoring fields, predicates,
field-aware mode where required, and fp16/U8/A0.50. `INCLUDE` metadata and
`auto_preload` remain rollout gates because they affect performance and
deployment capacity rather than result correctness; environments may
legitimately use different preload priorities.

## Candidate budget

Application candidate counts must remain within the II42 ranked-prefix fast
path. arXiv and PubMed use at most the reranker input limit of 50. Policy late
fusion starts each document/chunk leg at K=100 and asks for K+1 evidence. It
accepts the result only when the kth fused score exceeds the maximum possible
score of any unseen document. If that certificate fails, it expands both legs
through 200, 400, 800, 1600, and 3200; failure at 3200 raises an error instead
of returning an unproven ranking. Increasing unrelated reranker input does not
improve this recall certificate and can force a more expensive exact path.
