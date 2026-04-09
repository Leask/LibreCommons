# Third Data Source Integration Plan (policy_ca)

## 1. Goals and Scope

Integrate the new `policy_ca` data source into `api` and provide
tool-based search behavior consistent with the existing search agent.
Integration is function-level migration inside this project, with no external
HTTP bridge.

This phase only covers `policy_ca` (California policy/legal corpus) and reuses
the current infrastructure:
- Embedding: project-default Snowflake embedding model
- Rerank: existing rerank pipeline
- Post-processing: existing LLM/native processing pipeline

## 2. Confirmed Principles (Discussion Outcomes)

1. No HTTP bridge; integration must be function-level in this repository.
2. Behavior must align with current API/agent contracts
   (follow existing data source implementations).
3. Unified identifier format is extended to:
   - `policy_ca:doc_text_id:<uuid>`
   - `policy_ca:chunk_id:<uuid>`
4. Search should not be exposed as a rigid mode switch. Follow the existing
   "parameterized wrapper" pattern and expose controllable retrieval parameters
   (index type, weights, etc.) for LLM decision-making.
5. In-document chunk search must be supported.
6. `get_meta_by_id` and `get_markdown_by_id` must dispatch `policy_ca`.
7. Time filtering is optional and disabled by default.

## 3. Database Validation Results (`ii_dev`)

Connection and required schema/tables were verified and are directly usable for
retrieval:
- Schema: `sage_us_ca`
- Core tables: `chunk`, `embedding`, `doc_text`, `doc_version`, `doc_work`,
  `source`, `jurisdiction`, `issuing_body`

Retrieval capability validation:
- BM25 retrieval available (`chunk_bm25_idx`)
- Vector retrieval available (`embedding_256` with vchordrq index)
- Embedding model follows global default config
  (`Snowflake/snowflake-arctic-embed-m-v2.0`); no source-specific override

Available filter dimensions (validated with enums/values in DB):
- `instrument_type`
- `bindingness`
- `binding_scope`
- `doc_status`

Note: date field coverage is not uniform, so time filtering remains optional
and defaults to no date restriction.

## 4. Target Architecture

### 4.1 New Bridge Module

Add `lib/_policy_ca.py` with responsibilities aligned to existing bridges:
- Query config model (exposed through tool schema)
- SQL construction and execution (BM25 / vector / hybrid)
- Result normalization to agent-compatible format

### 4.2 Query Parameters and Retrieval Strategy

Follow the existing wrapper/weight style; do not add a standalone mode API:
- LLM can set lexical/vector weights
- Weight combinations decide single-path or hybrid retrieval
- Hybrid merging follows existing flow (RRF or current weighted merge)

### 4.3 Filter Alignment (Exposed to Tools)

Initial filter support (wrapped with current project conventions):
- `source_slugs`
- `source_slug_like`
- `instrument_types`
- `bindingness`
- `binding_scope`
- `doc_status`
- `jurisdiction_codes`
- `issuing_body_ids`
- `issuing_body_names`
- `date_range_start` (optional, default `None`)
- `date_range_end` (optional, default `None`)

### 4.4 Identifier Parsing

Extend `parse_identifier` in `lib/shared.py` to support:
- `policy_ca:doc_text_id:<uuid>`
- `policy_ca:chunk_id:<uuid>`

Externally returned IDs must follow this format so downstream meta/markdown and
in-document search can reuse the same identifier flow.

### 4.5 In-Document Chunk Search

Extend in-document chunk logic in `lib/iic_agent.py` with a `policy_ca` branch:
- `policy_ca` does not use `ts_document_chunks`
- Query `sage_us_ca.chunk` and `sage_us_ca.embedding` directly
- If input is `chunk_id`, resolve to `doc_text_id` first, then search chunks
  within that document

### 4.6 Meta/Markdown Dispatch

Extend `policy_ca` support in:
- `get_meta_by_id`
- `get_markdown_by_id`

Requirement: output format must remain consistent with existing sources to
avoid upper-layer branching.

### 4.7 API and MCP Integration

Add `policy_ca` entry points in `server.py`, aligned with current source
patterns:
- REST query route (name aligned with existing conventions)
- MCP route/tool registration

## 5. Implementation Steps (Execution Checklist)

1. Create `lib/_policy_ca.py` and migrate core search functions/SQL.
2. Integrate query config/tool schema and expose retrieval weights/filters.
3. Update `lib/shared.py` and extend `parse_identifier`.
4. Extend `get_meta_by_id` and `get_markdown_by_id` dispatch.
5. Extend `lib/iic_agent.py` in-document chunk search branch.
6. Add API/MCP routes in `server.py`.
7. Add/update tests for query, meta, markdown, and chunk-in-document paths.
8. Run regression tests and validate behavior parity with existing sources.

## 6. Acceptance Criteria

1. Agent can call `policy_ca` and receive normalized search results.
2. Lexical/vector/hybrid retrieval is supported through existing weight-based
   wrappers.
3. All defined filters work; time filtering remains off by default.
4. `doc_text_id` and `chunk_id` are both parseable and fully traceable.
5. In-document chunk search works for `policy_ca`.
6. Meta/markdown retrieval works and matches existing source output format.
7. Related tests pass without clear behavior regression.

## 7. Development Constraints

- Every implementation step must map back to this document.
- If requirements or field mapping change, update this document first.
- Prefer reuse of current abstractions/infrastructure; avoid parallel frameworks.

## 8. Implementation Progress (Current)

- [x] Added `lib/_policy_ca.py` with function-level retrieval migration and
  query wrapper logic.
- [x] Extended `lib/shared.py` `parse_identifier` to support
  `policy_ca:doc_text_id` and `policy_ca:chunk_id`.
- [x] Extended `lib/iic_agent.py`:
  `query_policy_ca_tool` registration, `get_meta_by_id` /
  `get_markdown_by_id` dispatch, and policy chunk-in-document branch.
- [x] Extended `server.py` with `/api/query/policy-ca` and MCP
  `/query/policy-ca`.
- [x] Added tests:
  `tests/test_policy_ca_unit.py`,
  `tests/test_policy_ca_query_api.py`.
- [x] Fixed `chunk_id` meta behavior: querying `policy_ca:chunk_id` now returns
  `extended.chunk_id` aligned with the requested chunk, not the first chunk
  in the document.
- [x] Added filter validation coverage
  (`instrument_types` + `doc_status`) and `chunk_id` route validation.
- [x] Extended `/api/knowledge/cutoff` response with
  `policy_ca_cutoff_date` and aligned MCP response model.
- [x] Added deeper coverage:
  multi-filter combinations, future-date empty results, `chunk_id` markdown
  retrieval, invalid `chunk_id` status code, chunk-in-document boundaries
  (vector/fallback/not found), hybrid `weighted`, and filters-only retrieval
  (no topic).
- [x] Improved retrieval resilience:
  when `vector_weight > 0` and TEI embedding is unavailable, `query_policy_ca`
  degrades to BM25 automatically (even when `bm25_weight=0`) and skips cache
  writes for degraded results. If only descriptions exist and keywords are
  missing, descriptions are reused as BM25 query text.
- [x] Added agent output template support:
  system instruction now includes a policy/legal result template to avoid using
  paper-specific fields in policy scenarios.
- [x] Added A2A data-mode end-to-end tests:
  `query_policy_ca_documents -> get_document_meta -> get_document_markdown`,
  including meta lookup for `policy_ca:chunk_id`.
- [x] Extended A2A data method dispatch:
  added `query_document_chunks` and end-to-end coverage for both `doc_text_id`
  and `chunk_id` chunk-in-document queries.
- [x] Added `query_document_chunks` parameter/error-path tests:
  missing `id`, missing `topic_or_keyword`, non-integer `limit`,
  `limit <= 0`, and document-not-found branches.
- [x] Added A2A text-mode end-to-end test:
  natural-language policy query returns a unified `policy_ca:` identifier.
- [x] Added MCP end-to-end test:
  `query_policy_ca` chained with `get_document_markdown`.
- [x] Added policy_ca observability logs:
  retrieval plan (bm25/vector/hybrid/degraded), per-path raw counts, and final
  merge summary.
- [x] Aligned document existence semantics:
  `policy_ca:doc_text_id` parse path validates existence and chunk-in-document
  returns `Document not found` for missing documents.
- [x] Fixed tool registration dedup:
  `register_tool` now overwrites by function name to avoid Gemini
  `Duplicate function declaration` errors.
- [x] Base regression complete: `tests/api/test_basic_apis.py` passed.
- [x] Added tool registration regression test:
  `tests/lib/test_ai_registry.py` ensures only one copy per tool name.
- [x] Regression supplements completed:
  `tests/api/test_agent_send.py` full pass,
  `tests/api/test_query_apis.py -k "not pubmed"` pass,
  `tests/api/test_basic_apis.py` full pass.
- [x] Upgraded test strategy to no-mock:
  removed `patch/AsyncMock/Mock` dependencies in relevant tests and replaced
  with real integration paths.
  `tests/api/test_policy_ca_unit.py`, `tests/lib/test_arxiv.py`,
  `tests/api/test_chunks_ready.py`, and `tests/lib/test_pubmed.py` were
  rewritten and validated.
- [x] Switched policy_ca tests to DB-sampled real data:
  added `tests/api/policy_ca_data.py` and removed `pytest.skip` branches from
  `tests/api/test_policy_ca_*` to prevent silent test gaps.
- [x] Updated `tests/api/test_chunks_ready.py` policy path to no-skip:
  uses sampled real IDs from `tests/api/policy_ca_data.py` instead of
  `LIMIT 1 + skip`.
- [x] Stabilized A2A text test:
  `tests/api/test_policy_ca_a2a_text.py` now uses a shorter metadata path and
  bounded retry for blocking requests to reduce timeout flakes.
- [x] Resolved PubMed query regression blocker:
  added root-level maintenance script
  `scripts/add_ts_pubmed_bm25_indexes.py` to build missing BM25 indexes on
  `pubmed.ts_pubmed_article_abstracts` and
  `pubmed.ts_pubmed_article_introductions`.
  Validation run: `pytest -q tests/api/test_query_apis.py -k pubmed` passed.

## 9. Implementation Summary (policy_ca)

This integration follows "function-level migration + existing infrastructure
reuse" and is now end-to-end across API / MCP / A2A / agent toolchain for
`policy_ca`, aligned with existing source behavior contracts.

Key outcomes:
- Bridge: added `lib/policy_ca.py` for BM25/vector/hybrid retrieval, filter
  assembly, meta/markdown, and in-document chunk search.
- ID protocol: fully wired
  `policy_ca:doc_text_id:<uuid>` and `policy_ca:chunk_id:<uuid>`.
- Dispatch flow: `api/agent.py` now handles query/meta/markdown/chunks for
  `policy_ca` and registers `query_policy_ca_tool`.
- External interfaces: `api/service.py` now exposes `/api/query/policy-ca` and MCP
  `/query/policy-ca`.
- Resilience: vector retrieval degrades to BM25 when TEI is unavailable and
  degraded results are excluded from cache writes.
- Consistency fixes: `chunk_id` meta behavior and document-not-found semantics
  were aligned.
- General stability: `register_tool` dedup fix removed duplicate function
  declaration failures.

Conclusion: all development required to support the new `policy_ca` data source
has been completed.

## 10. Test Method and Recording Standard

### 10.1 Preconditions

Before running tests, verify:
- PostgreSQL is reachable (`ii_dev`, including `sage_us_ca` tables/indexes)
- TEI service is available (vector retrieval path)
- `GEMINI_API_KEY` is available (A2A/MCP/agent tests)
- No-mock policy is enforced:
  do not use `patch/Mock/AsyncMock`; run against real services
- policy_ca tests are DB-sampled via `tests/api/policy_ca_data.py` using real
  `doc_text_id/chunk_id`

### 10.2 Recommended Test Order (Repeatable)

1. Core policy_ca acceptance:

```bash
pytest -q \
  tests/api/test_policy_ca_unit.py \
  tests/api/test_policy_ca_query_api.py \
  tests/api/test_policy_ca_a2a_api.py \
  tests/api/test_policy_ca_a2a_text.py
```

2. Base API regression:

```bash
pytest -q tests/api/test_basic_apis.py
```

3. Query regression (excluding PubMed, if needed in constrained environments):

```bash
pytest -q tests/api/test_query_apis.py -k "not pubmed"
```

4. Full PubMed query regression (after BM25 index bootstrap):

From repo root (`/Users/leask/Documents/II/commons-dev`):

```bash
python3 scripts/add_ts_pubmed_bm25_indexes.py
```

Then in `api`:

```bash
pytest -q tests/api/test_query_apis.py -k pubmed
```

5. Agent end-to-end regression:

```bash
pytest -q tests/api/test_agent_send.py -s
```

6. Tool registration guard:

```bash
pytest -q tests/lib/test_ai_registry.py
```

7. Additional no-mock integration coverage:

```bash
pytest -q \
  tests/api/test_policy_ca_unit.py \
  tests/lib/test_arxiv.py \
  tests/api/test_chunks_ready.py \
  tests/lib/test_pubmed.py
```

8. A2A text stability regression (optional, run 2-3 times):

```bash
pytest -q \
  tests/test_policy_ca_a2a_text.py::test_policy_ca_a2a_text_query_returns_policy_identifier
```

### 10.3 Coverage Focus

- Retrieval paths: BM25 / vector / hybrid (including weighted)
- Filters: single and combined filters, plus filters-only (empty query)
- ID flow: `doc_text_id` / `chunk_id` parse, meta, markdown
- Chunk-in-document: both entry IDs, vector path, fallback, not found
- A2A data:
  `query_policy_ca_documents`, `get_document_meta`,
  `get_document_markdown`, `query_document_chunks`
- A2A text: natural-language queries returning `policy_ca:` unified IDs
- MCP: `query_policy_ca` chained with `get_document_markdown`
- Resilience: TEI degradation behavior and cache behavior

### 10.4 Test Record Template (Fill per Regression Round)

```text
Run Time:
Branch / Commit:
Environment:
  - DB:
  - TEI:
  - GEMINI_API_KEY:
Commands:
Results:
  - Passed:
  - Failed:
Known Blockers:
  -
Notes:
  -
```

### 10.5 Current Known Blockers

- None for `policy_ca`.
- Historical note: PubMed query regression was previously blocked by missing
  BM25 indexes on `pubmed.ts_*` tables and is now resolved via
  `scripts/add_ts_pubmed_bm25_indexes.py`.
