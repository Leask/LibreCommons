# psql_bm25s Migration Notes

Date: 2026-03-26

## Purpose

This note captures what `commons-dev` should expect if it replaces the
current BM25 extension with `psql_bm25s`.

This is not a drop-in replacement plan. The question here is narrower:

- does `psql_bm25s` now provide the search capabilities this project
  needs
- are there equivalent or similar query shapes that remain practical
- can query-scoped scores be retrieved conveniently enough for later
  fusion, normalization, and ranking logic

Current answer:

- yes, the core retrieval and score-carrying capabilities are now
  largely covered
- no, the migration is not a one-line operator swap
- the main migration cost is schema and query-builder adaptation, not
  missing BM25 functionality

## What This Project Currently Depends On

The current search layer depends on ParadeDB-style SQL in three broad
ways:

1. BM25 predicate syntax:
   - `column @@@ 'query string'`
2. Query-scoped score projection:
   - `paradedb.score(id)`
3. ParadeDB DDL and raw-text indexing:
   - `USING bm25 (...)`
   - `WITH (key_field='id')`

The project also depends on multi-field usage patterns:

- search one field at a time and keep each field's score separately
- fuse those scores in Python
- combine BM25 with metadata filters
- combine BM25 with vector scores and reranking

## Capability Coverage Against psql_bm25s

### 1. Single-field BM25 filtering and ranking

Covered.

Equivalent surfaces now available in `psql_bm25s`:

- exact result APIs:
  - `psql_bm25s_search_result(...)`
  - `psql_bm25s_search_query_result(...)`
- score-carrying hit APIs:
  - `psql_bm25s_hits(...)`
  - `psql_bm25s_search(...)`
- SQL predicate/filter surfaces:
  - `@@`
  - `@@@ psql_bm25s_query(...)`

Practical read:

- if a search path only needs "match + sort + top-k", this is already
  covered
- the recommended canonical path remains the result/hit APIs

### 2. Multi-field BM25 search

Covered.

Equivalent surfaces now available:

- `psql_bm25s_field_query(...)`
- `psql_bm25s_field_queries(...)`
- `psql_bm25s_search_field_queries(...)`
- `psql_bm25s_search_fields(...)`
- `psql_bm25s_fuse_results(...)`

Practical read:

- this is suitable for title / abstract / introduction or title /
  chunk-text style search
- each field can still be queried separately if the application wants
  explicit field-local scores
- fused field-aware search is now available directly in SQL if the
  application wants a combined final score

### 3. Query-scoped score retrieval

Covered.

Important distinction:

- `psql_bm25s` does not intentionally emulate a generic
  `score(id)` scalar function
- instead, it returns scores from the query execution itself

Recommended score-carrying surfaces:

- `psql_bm25s_hits(...)`
- `psql_bm25s_search(...)`
- `psql_bm25s_search_result(...)`

Why this is acceptable:

- the application needs scores for the current query
- these APIs already return the current query's score together with the
  matched row identity
- those scores are easier to use safely in later normalization and
  fusion because they come from the query result itself, not from a
  detached row-by-row scalar call

### 4. Filtered ranked queries

Covered.

Recommended shape:

- use BM25 retrieval to produce top-k hits with scores
- join those hits back to business rows
- apply additional relational filters either:
  - inside the candidate set, or
  - around the candidate-producing query, depending on the filter type

This is already compatible with the current service need to combine:

- BM25
- metadata filters
- reranking
- vector-derived ranking signals

### 5. Replica / HA expectations

`psql_bm25s` is materially better aligned with this project's
availability goals than the current ParadeDB Community setup.

This matters because the current search stack already needed a
primary-only hotfix due to BM25 instability on physical replicas.

Migration implication:

- routing logic should no longer be tied only to markers such as
  `@@@` or `paradedb.score(`
- after migration, routing should be updated to reflect the new search
  contract and revalidated against the actual deployed topology

## Where Migration Cost Still Exists

### 1. Schema and indexing model

This is the largest migration cost.

Current application schema assumes ParadeDB-style raw-text indexing:

- create BM25 indexes directly on `VARCHAR` / `TEXT` columns
- rely on ParadeDB to manage the search-side text representation

`psql_bm25s` is currently most natural when the application has explicit
tokenized search columns, typically:

- `text[]`
- or `int4[]`

That means migration likely requires:

- adding tokenized search columns
- deciding where tokenization happens
  - ingest pipeline
  - background job
  - ETL / refresh process
- updating index DDL to target those token columns instead of raw text

### 2. Query-builder adaptation

This is the second-largest migration cost.

Current query builders construct:

- ParadeDB raw query strings
- `@@@` predicates over raw text columns
- `paradedb.score(id)` projections

Migration will require:

- switching query builders to emit `psql_bm25s_query(...)` or the
  exact result APIs
- deciding where to use:
  - explicit per-field retrieval
  - fused field-aware retrieval
- replacing score projection logic with hit/result joins

### 3. Raw fielded query language compatibility

Partially covered, but not as a raw language-compatible surface.

If the application expects a query language that looks like:

- `title:"..."^2 abstract:"..."^1.2`

then the preferred migration path is:

- structured field-aware queries in SQL
- or explicit per-field retrieval plus fusion

not:

- emulating a full ParadeDB-compatible parser

This is a design choice, not a missing retrieval capability.

## How Scores Should Be Retrieved After Migration

The most useful migration pattern is:

1. run a BM25 query through a score-carrying result surface
2. join the returned hits to the application table or view
3. keep `score` as a first-class query output
4. normalize or fuse those scores in application logic if needed

### Recommended single-field pattern

```sql
SELECT d.id, d.title, h.score
FROM psql_bm25s_hits(
    'docs_title_bm25_idx'::regclass,
    'cancer therapy',
    30
) AS h
JOIN docs AS d ON d.ctid = h.ctid
ORDER BY h.score DESC, d.id;
```

### Recommended multi-field pattern

```sql
SELECT d.id, d.title, h.score
FROM psql_bm25s_hits(
    psql_bm25s_search_fields(
        ARRAY[
            'docs_title_bm25_idx'::regclass,
            'docs_abstract_bm25_idx'::regclass,
            'docs_intro_bm25_idx'::regclass
        ],
        'cancer therapy',
        ARRAY[3.0, 1.5, 1.0],
        30,
        60
    )
) AS h
JOIN docs AS d ON d.ctid = h.ctid
ORDER BY h.score DESC, d.id;
```

### If separate field-local scores are needed

Do not collapse too early.

Instead:

- run one query per field
- keep each field's returned `score`
- fuse in SQL or Python later

This best matches the current application's existing
`title_bm25_score` / `abstract_bm25_score` / `introduction_bm25_score`
style of downstream logic.

## Practical Migration Read By Search Surface

### policy-style chunk search

Best fit.

Why:

- largely single-field
- filter + sort + limit
- score needed for later fusion with vector signals

Migration difficulty:

- moderate, but straightforward

### arXiv-style fielded search

Covered, but requires structured field-aware migration.

Why:

- title / abstract / introduction can be represented as:
  - explicit per-field searches, or
  - `psql_bm25s_search_fields(...)`

Migration difficulty:

- moderate

### PubMed-style multi-source search

Covered, but requires the most schema work.

Why:

- several fields are searched independently
- scores are carried separately
- later ranking/fusion stages rely on those score components

Migration difficulty:

- moderate to high
- not because BM25 capabilities are missing
- but because search-facing schema and tokenization need more planning

## What Is Still Not A Good Goal

These should not be treated as migration targets:

- full drop-in `@@@` compatibility for raw text columns
- generic `paradedb.score(id)` emulation
- full ParadeDB query-language compatibility

Those goals would push the migration toward surface imitation rather
than a stable, performant retrieval design.

## Recommended Migration Order

1. Migrate one single-field search surface first
   - ideally the policy-style chunk search path
2. Add tokenized search columns and `psql_bm25s` indexes
3. Replace `paradedb.score(id)` with score-carrying hit/result queries
4. Rebuild the multi-field search paths on top of:
   - explicit per-field hits, or
   - `psql_bm25s_search_fields(...)`
5. Update routing logic so it no longer keys only on ParadeDB markers
6. Revalidate replica behavior and query plans

## Bottom Line

From a capability perspective, `psql_bm25s` is now close enough for this
project's real BM25 needs.

What remains is not "the extension cannot do it", but:

- schema adaptation
- tokenization strategy
- SQL/query-builder migration
- score plumbing changes from scalar score projection to
  query-scoped hit/result surfaces

That is a meaningful migration, but it is now a practical engineering
task rather than a missing-feature blocker.
