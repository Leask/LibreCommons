# LibreCommons

LibreCommons is the community continuation of II-Commons. The current code
and its development history are on `main`; the
[`archive/public-before-community`](https://github.com/Leask/LibreCommons/tree/archive/public-before-community)
branch keeps the earlier public tree, including the standalone Commons Store.
The older production deployment workflows are retained in Git history, not
enabled on the community default branch. The deployment examples below
describe the inherited II-Commons configuration, not a LibreCommons service.

II-Commons is a backend retrieval and ingestion workspace built around one
shared PostgreSQL schema, one API service, and one ingestion service.

The current production surfaces are:

- REST under `/api`
- MCP under `/api/mcp`
- A2A under `/api/a2a`

The current corpora are:

- arXiv
- PubMed / PMC
- Policy/legal documents and public registers across US jurisdictions,
  Singapore, the UK, Kazakhstan, EAEU, historical EUR-Lex and the UN Security
  Council. See [the policy catalog](DATABASE.md#policy) for exact coverage.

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
  - long-running ingestion scheduler for arXiv and PubMed
- `lib/`
  - shared retrieval, AI, DB, document, and source modules
- `tests/api`
  - REST, MCP, A2A, and agent-path coverage
- `tests/lib`
  - source modules and shared-library coverage
- `tests/hamster`
  - ingestion orchestration coverage

Additional component docs:

- [api/README.md](api/README.md)
- [hamster/README.md](hamster/README.md)
- [tests/api/README.md](tests/api/README.md)
- [DATABASE.md](DATABASE.md)

## Current identifiers

Unified document IDs are part of the public contract:

- `arXiv:<paper_id>`
- `DOI:<doi>`
- `PMCID:PMC<pmcid>`
- `PMID:<pmid>`
- `Policy:US-CA:<uuid>`
- `Policy:US-TX:<uuid>`
- `Policy:US-WA:<uuid>`

Policy documents are exposed only at the document level. Chunk IDs are
internal and are not public entrypoints.

For PubMed, the system accepts PMCID and PM forms, but standard output should
prefer the PMCID-based identifier when it is available.

## Prerequisites

- Python 3.14
- PostgreSQL 18 with II42 installed for the corpus tables already loaded in
  `commons`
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
exit immediately if they are missing or invalid. The API also checks every
configured read node for required II42 search indexes and exits before serving
traffic if any production index is missing or not `query_ready`.

`AZURE_OPENAI_DEPLOYMENT` should point at the main agent model. Set
`AZURE_OPENAI_DEPLOYMENT_FAST` to a cheaper, lower-latency deployment such as
`gpt-5.4-mini`; REST and MCP refine calls use that fast deployment while the
main conversational agent continues to use the stronger main deployment.

Agent search topics and optional query refinement default to English while
preserving exact titles, names and identifiers. Policy searches may also use
original-language legal terms or quotations. Replies follow the user's latest
message language. With refinement disabled, REST/MCP pass the caller's query
through unchanged.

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

Start the complete Docker deployment from the repository root:

```bash
docker compose up -d --build --remove-orphans
```

Alternatively, keep deployment-specific environment files in `deploy/` and
use the deployment helper:

```bash
deploy/up.sh
```

Both entrypoints start the API, hamster, frontend, Caddy, and Redis. Retrieval
is executed by II42 in PostgreSQL; TEI and VectorChord are not application
services and are intentionally absent from the stack. Set `POSTGRES_NODES` in
`deploy/.env` to II42-ready read nodes. API and hamster startup validation will
fail closed if the required II42 version, query signatures, schema, or indexes
are not ready.

Run hamster for one dataset only:

```bash
python3 -m hamster arxiv
python3 -m hamster pubmed
```

Reset OAI cursor progress before a full re-harvest:

```bash
python3 -m hamster reset
```

## Database model

The project now assumes a single live schema:

- `commons`

Runtime-owned operational tables are created by bootstrap SQL and verified at
service startup. The application does not create or migrate tables lazily.

Runtime-managed operational tables:

- API startup
  - `commons.agent_sessions`
  - `commons.agent_history`
  - `commons.agent_tasks`
  - `commons.user_keys`
  - `commons.user_usage`
  - `commons.user_usage_limits`
  - `commons.sys_cache`
- hamster / source workers
  - `commons.sys_oai`
- shared operational infrastructure
  - `commons.sys_chunks`
  - `commons.sys_locks`

Primary corpus tables:

- `commons.data_arxiv`
- `commons.data_arxiv_organizations`
- `commons.data_pubmed`
- `commons.data_pubmed_journals`
- `commons.data_pubmed_citation`
- `commons.data_policy_<corpus>` and `commons.data_policy_<corpus>_chunks`
  for each registered corpus in `lib/policy_catalog.py`
- `commons.data_policy_issuing_body`
- `commons.data_policy_jurisdiction`
- `commons.data_policy_source`

See [DATABASE.md](DATABASE.md) for the current table layout and ownership
model.

Bootstrap SQL for a fresh database lives in:

- [scripts/bootstrap_commons_schema.sql](scripts/bootstrap_commons_schema.sql)
- [scripts/bootstrap_commons_indexes.sql](scripts/bootstrap_commons_indexes.sql)
- [scripts/prepare_commons_ii42_filter_schema.sql](scripts/prepare_commons_ii42_filter_schema.sql)
- [scripts/prepare_commons_ii42_scope_indexes.sql](scripts/prepare_commons_ii42_scope_indexes.sql)

Run the schema file first, load corpus data, then run the indexes file to
build constraints, foreign keys, metadata indexes, and the II42 unified
posting indexes. For an empty test database without corpus data, run only the
schema file; semantic II42 indexes should be built after data loading.

Unfiltered arXiv and PubMed retrieval uses planner-native scalar
`ii42_query(...)`. Filtered retrieval uses the structured-predicate overload
so II42 computes top-k inside the exact metadata scope; PostgreSQL remains the
MVCC predicate resolver when a same-root scope posting cannot answer it.
PubMed partial dates use generated start/end bounds so interval-overlap
semantics remain exact. Document chunk search intentionally keeps a
statement-local `tid[]` scope because it ranks only inside one known document.
For an existing large database, run the filter-schema preparation separately in
a maintenance window before starting the II42 candidate builds.
The candidate-index preparation creates candidate indexes only; candidate
names are not an application contract, and the script never swaps or drops a
production index.

The complete request and rollout contract is documented in
[docs/ii42-query-contract.md](docs/ii42-query-contract.md).

Application processes use stable II42 index names only. Candidate roots must
be validated and renamed before an application node is started against them.

PubMed citation-derived maintenance is documented in
[docs/pubmed-impact-maintenance.md](docs/pubmed-impact-maintenance.md).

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
  `lib/policy.py`.
- API dispatch stays inside the local process. No external HTTP bridge is used
  between the API layer and source modules.
- REST and MCP must stay behaviorally aligned.
- A2A should stay aligned at the corpus/tool level, but remains the
  conversational agent surface rather than a deterministic RPC layer.
- arXiv and PubMed support on-the-fly markdown and chunk preparation through
  `commons.sys_chunks`.
- Policy chunks are precomputed in the per-jurisdiction
  `commons.data_policy_*_chunks` tables.
- Legacy schema migrations are no longer part of the supported runtime.

## Notes on legacy state

The repository used to carry migration scripts and historical schema notes.
Those are intentionally being removed from the active path.

If you are working from an older database snapshot, do not expect in-place
upgrade scripts inside this repository. The supported path is to provision the
current schema shape directly from the bootstrap SQL above.
