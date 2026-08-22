# II42 Query Contract

Commons uses II42 as its only ranked retrieval engine. Vector columns may
remain as ingestion compatibility data, but API processes do not encode query
vectors, prewarm VectorChord indexes, or merge results from a second search
lifecycle.

## Request matrix

| Request | II42 path | Required scope metadata |
| --- | --- | --- |
| arXiv text search | field-aware title + abstract | none |
| arXiv date/category/organization filter | filtered field-aware search | \`publish_date\`, \`categories\`, \`organizations\` |
| PubMed text search | field-aware title + abstract | none |
| PubMed exact-day filter | filtered field-aware search | \`publish_date\` |
| PubMed partial-date interval | filtered field-aware search | \`publish_date_start_bound\`, \`publish_date_end_bound\`, \`publish_date_has_day\` |
| PubMed category/journal filter | filtered field-aware search | \`categories\`, \`journal_title\` |
| Policy search | document and chunk II42 indexes | none |
| Search inside a system document | filtered chunk search | \`document_id\` |
| Search inside a policy document | filtered chunk search | the corpus-specific policy document ID |

Filters are evaluated inside \`ii42_search(...)\`. A SQL \`WHERE\` clause applied
after global top-k is not an acceptable substitute because it changes
filtered-top-k semantics.

## Deployment gate

On an existing database, first run
\`scripts/prepare_commons_ii42_filter_schema.sql\` during a declared maintenance
window. It installs the generated PubMed bounds and their planner indexes but
does not create or alter an II42 index. Adding stored generated columns may
rewrite an older PubMed table; all three columns share one \`ALTER TABLE\` so the
operation performs at most one rewrite when they are all missing.

After that schema gate completes, run
\`scripts/prepare_commons_ii42_scope_indexes.sql\` to create the versioned II42
candidates. The latter includes the schema preparation idempotently, but it
does not swap or drop production indexes.

For every read node:

1. Verify generated PubMed bounds exist.
2. Verify every production II42 index has the required \`INCLUDE\` columns.
3. Wait for each candidate to be valid, ready, and query-ready.
4. Compare filtered results with the equivalent SQL predicate.
5. Check selective and broad-filter latency.
6. Swap index names in a short transaction.
7. Restart or reload application workers only after all read nodes expose the
   same contract.

Mixed read pools are invalid. Routing the same request between nodes with
different scope columns can alternate between success, timeout, and a missing
filter-column error.

## Candidate budget

Application candidate counts must remain within the II42 ranked-prefix fast
path. arXiv, PubMed, and each Policy document/chunk leg currently use at most
the reranker input limit of 50. Increasing the request to 300 does not improve
the 50-document reranker input and can force a materially more expensive exact
path.
