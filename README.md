# II-Commons

II-Commons is a backend retrieval and ingestion workspace built around one
shared PostgreSQL schema, one API service, and one ingestion service.

The current production surfaces are:

- REST under `/api`
- MCP under `/api/mcp`
- A2A under `/api/a2a`

The current corpora are:

- arXiv
- GitHub repository markdown sources
- PubMed / PMC
- US state policy documents for California, Texas, and Washington

The current runtime is intentionally simplified:

- source retrieval lives in `lib/`
- API orchestration lives in `api/`
- ingestion orchestration lives in `hamster/`
- operational tables live in `commons`
- legacy migration paths are no longer supported

## Repository layout

- `api/`
- unified FastAPI service for REST, MCP, and A2A
  - A2A is text/task oriented; deterministic query and document operations
    live on REST/MCP
- `hamster/`
  - long-running ingestion scheduler for arXiv, PubMed, and GitHub repos
- `lib/`
  - shared retrieval, AI, DB, document, and source modules
- `tests/api`
  - REST, MCP, A2A, and agent-path coverage
- `tests/lib`
  - source modules and shared-library coverage
- `tests/hamster`
  - ingestion orchestration coverage

Additional component docs:

- [api/README.md](/Users/leask/Documents/II/commons-dev/api/README.md)
- [hamster/README.md](/Users/leask/Documents/II/commons-dev/hamster/README.md)
- [tests/api/README.md](/Users/leask/Documents/II/commons-dev/tests/api/README.md)
- [DATABASE.md](/Users/leask/Documents/II/commons-dev/DATABASE.md)

## Current identifiers

Unified document IDs are part of the public contract:

- `arXiv:<paper_id>`
- `DOI:<doi>`
- `PMCID:PMC<pmcid>`
- `PMID:<pmid>`
- `Policy:US-CA:<uuid>`
- `Policy:US-TX:<uuid>`
- `Policy:US-WA:<uuid>`
- `GitHub:<owner>/<repo>@<branch>:<path>`

Policy documents are exposed only at the document level. Chunk IDs are
internal and are not public entrypoints.

For PubMed, the system accepts PMCID and PM forms, but standard output should
prefer the PMCID-based identifier when it is available.

## Prerequisites

- Python 3.14
- PostgreSQL with the required vector and BM25 extensions installed for the
  corpus tables already loaded in `commons`
- A reachable TEI endpoint for embeddings
- Azure OpenAI / OpenAI-compatible deployment for the live agent path
- A fast Azure OpenAI deployment for lightweight refine calls
- S3-compatible object storage for document cache objects
  (`index.md`, `index.png`, and `assets/`)

Required:

- Google Discovery Engine credentials for the reranker

## Installation

From the repository root:

```bash
python3 -m pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` before starting services.

The API and hamster processes validate reranker credentials during startup and
exit immediately if they are missing or invalid.

`AZURE_OPENAI_DEPLOYMENT` should point at the main agent model. Set
`AZURE_OPENAI_DEPLOYMENT_FAST` to a cheaper, lower-latency deployment such as
`gpt-5.4-mini`; REST and MCP refine calls use that fast deployment while the
main conversational agent continues to use the stronger main deployment.

`sample.env` is kept as a synchronized mirror of `.env.example`.

Optionally set `API_PUBLIC_ROOT` to the public API service origin, without a
trailing path. The application appends protocol paths such as `/api/mcp`,
`/api/a2a`, `/api`, and `/sitemaps` itself. If this is not set, the service falls back to
`http://localhost:${API_SERVER_PORT}` where no request origin is available.
For production this is currently:

```bash
API_PUBLIC_ROOT='https://commons.kalos.art'
```

Set `AUTH_ROOT` to the OAuth/OIDC root. The service derives authorization,
token, issuer, and userinfo URLs from that root.

## Running the services

Start the unified API service:

```bash
python3 -m api
```

Start the ingestion service:

```bash
python3 -m hamster
```

Run hamster for one dataset only:

```bash
python3 -m hamster arxiv
python3 -m hamster github-sync
python3 -m hamster pubmed
```

Register a tracked GitHub repo source:

```bash
.venv/bin/python -m scripts.register_github_repo owner/repo --branch main
```

GitHub repo ingestion tables are bootstrap-managed. Run the current schema and
index bootstrap before registering repos or starting `github-sync`.

Set `GITHUB_TOKEN` for authenticated GitHub API limits when syncing private
repos or larger public repos. Without a token, keep sync intervals conservative
to stay within GitHub's unauthenticated API limits. By default, GitHub sync
tracks `.md`, `.markdown`, `.mdx`, and `.txt` files, skips blobs larger than
`GITHUB_DOCUMENT_MAX_BYTES`, and only ingests text content that can be decoded
as UTF-8. `github-sync` also repairs previously synced GitHub documents whose
current `content_hash` is missing from `commons.sys_chunks`;
`GITHUB_CHUNK_REPAIR_LIMIT` controls the per-cycle repair batch size. GitHub
markdown chunking uses a Markdown-aware heading policy with UTF-8 byte budgets
(`GITHUB_DOCUMENT_CHUNK_TARGET_BYTES`, `GITHUB_DOCUMENT_CHUNK_MAX_BYTES`, and
`GITHUB_DOCUMENT_CHUNK_OVERLAP_BLOCKS`). Each chunk row stores a policy-derived
`content_hash`; when `GITHUB_CHUNK_POLICY_ID` changes, `github-sync` gradually
rebuilds affected documents through the normal repair queue.

Preview GitHub chunking without writing rows:

```bash
.venv/bin/python scripts/preview_github_chunks.py \
  'GitHub:owner/repo@main:path/to/doc.md'
```

GitHub repo management and document access are also exposed through the API:

- `POST /api/github/repos`
  - register one or more tracked repos
- `DELETE /api/github/repos`
  - delete one or more tracked repos and all synced documents
- `GET /api/github/repos`
  - list tracked repos and sync status
- `POST /api/query/github`
  - search synced GitHub markdown documents
  - searches already-prepared GitHub document chunks and aggregates matching
    chunks back to file-level results
- `GET /api/meta/GitHub:<owner>/<repo>@<branch>:<path>`
- `GET /api/markdown/plain/GitHub:<owner>/<repo>@<branch>:<path>`
- `GET /api/markdown/json/GitHub:<owner>/<repo>@<branch>:<path>`

Reset OAI cursor progress before a full re-harvest:

```bash
python3 -m hamster reset
```

## Database model

The project now assumes a single live schema:

- `commons`

Runtime-owned operational tables are auto-created or lazily ensured by the
services. Corpus tables are not recreated by the application; they must exist
already.

Runtime-managed operational tables:

- API startup
  - `commons.agent_sessions`
  - `commons.agent_history`
  - `commons.user_keys`
  - `commons.user_usage`
  - `commons.user_usage_limits`
  - `commons.sys_cache`
- hamster / source workers
  - `commons.sys_oai`
- lazy shared infrastructure
  - `commons.sys_chunks`
  - `commons.sys_locks`

Primary corpus tables:

- `commons.data_arxiv`
- `commons.data_arxiv_organizations`
- `commons.data_pubmed`
- `commons.data_pubmed_journals`
- `commons.data_pubmed_citation`
- `commons.data_policy_ca`
- `commons.data_policy_ca_chunks`
- `commons.data_policy_tx`
- `commons.data_policy_tx_chunks`
- `commons.data_policy_wa`
- `commons.data_policy_wa_chunks`
- `commons.data_policy_issuing_body`
- `commons.data_policy_jurisdiction`
- `commons.data_policy_source`

See [DATABASE.md](/Users/leask/Documents/II/commons-dev/DATABASE.md) for the
current table layout and ownership model.

Bootstrap SQL for a fresh database lives in:

- [scripts/bootstrap_commons_schema.sql](/Users/leask/Documents/II/commons-dev/scripts/bootstrap_commons_schema.sql)
- [scripts/bootstrap_commons_indexes.sql](/Users/leask/Documents/II/commons-dev/scripts/bootstrap_commons_indexes.sql)

Run the schema file first, load corpus data, then run the indexes file to
build constraints, foreign keys, BM25 indexes, and VectorChord indexes. For an
empty test database without corpus data, run only the schema file; the
`psql_bm25s` indexes in the indexes file are intended to be built after data
loading.

PubMed citation-derived maintenance is documented in
[docs/pubmed-impact-maintenance.md](/Users/leask/Documents/II/commons-dev/docs/pubmed-impact-maintenance.md).

## PostgreSQL planner statistics

PostgreSQL query plans depend on table and column statistics. Those statistics
are not the same thing as indexes:

- indexes provide access paths
- `ANALYZE` provides cardinality and distribution estimates so the planner can
  choose the right access path

After creating indexes on large tables, restoring a database, or running a
large backfill, run `ANALYZE` before judging query latency. Without fresh
statistics, PostgreSQL may still see the new index but misestimate selectivity,
choose an expensive plan, or trigger JIT for a query that should be
millisecond-scale.

For full database restores or large deployments, prefer:

```bash
vacuumdb --analyze-in-stages --dbname="$POSTGRES_DB"
```

For targeted migrations, analyze the affected table or columns directly. For
example, the PubMed citation reverse-lookup indexes need statistics on the
lookup and grouping columns:

```sql
ANALYZE commons.data_pubmed_citation (
    by_pmcid,
    pmcid,
    pmid,
    doi
);
```

This is a deployment or migration follow-up, not a periodic application task.
During normal operation PostgreSQL autoanalyze should maintain statistics as
tables change. Run manual `ANALYZE` again after bulk imports, restores, major
backfills, or when `EXPLAIN` shows severe row-count misestimates.

## Testing

Library and retrieval tests:

```bash
pytest -q tests/lib
```

Hamster tests:

```bash
pytest -q tests/hamster
```

API unit tests:

```bash
pytest -q -m unit
```

API end-to-end tests:

```bash
pytest -q -m e2e
```

Live model tests:

```bash
pytest -q -m llm
```

Convenience scripts:

```bash
./scripts/run_api_unit_tests.sh
./scripts/run_api_e2e_smoke.sh
./scripts/run_api_full_flow_tests.sh
./scripts/run_server_integration_tests.sh
```

## Current design rules

- Retrieval logic stays in `lib/arxiv.py`, `lib/pubmed.py`, and
  `lib/policy.py`, with GitHub repo source logic in `lib/github_repo.py`.
- API dispatch stays inside the local process. No external HTTP bridge is used
  between the API layer and source modules.
- REST and MCP must stay behaviorally aligned.
- A2A should stay aligned at the corpus/tool level, but remains the
  conversational agent surface rather than a deterministic RPC layer.
- arXiv and PubMed support on-the-fly markdown and chunk preparation through
  `commons.sys_chunks`.
- GitHub prepares document cache and `commons.sys_chunks` rows during
  `github-sync`; query reads only ready chunks and returns a readiness message
  when synced GitHub documents are still waiting for background chunk
  preparation.
- GitHub chunk rows are versioned by a policy-derived `content_hash` based on
  the source file Git blob id and `GITHUB_CHUNK_POLICY_ID`. They are rebuilt
  when the tracked file content changes, when the configured chunk policy
  changes, or when the background worker finds an existing synced document
  without matching chunks.
- Policy chunks are precomputed in the per-jurisdiction
  `commons.data_policy_*_chunks` tables.
- Legacy schema migrations are no longer part of the supported runtime.

## Notes on legacy state

The repository used to carry migration scripts and historical schema notes.
Those are intentionally being removed from the active path.

If you are working from an older database snapshot, do not expect in-place
upgrade scripts inside this repository. The supported path is to provision the
current schema shape directly from the bootstrap SQL above.
