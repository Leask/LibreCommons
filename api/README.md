# Retrieval API Service

The API service exposes the current II-Commons retrieval stack through one
FastAPI process with three mounted surfaces:

- REST under `/api`
- MCP under `/api/mcp`
- A2A under `/api/a2a`
  - text/task oriented only

The service queries the live corpus tables in `commons` directly. It does not
proxy retrieval through a separate search microservice.

## Supported corpora

- arXiv
- PubMed / PMC
- Policy/legal documents and public registers from the jurisdictions listed
  in [DATABASE.md](../DATABASE.md#policy).

Unified public identifiers:

- `arXiv:<paper_id>`
- `DOI:<doi>`
- `PMCID:PMC<pmcid>`
- `PMID:<pmid>`
- `Policy:<jurisdiction>:<uuid>`, including `Policy:SG:<uuid>`,
  `Policy:US-FL-MIAMI:<uuid>` and the existing US state IDs

Policy retains one REST `/api/query/policy` and one MCP `query_policy` tool.
The optional `options.jurisdictions` enum selects corpus partitions; omitting
it searches all registered corpora. Selecting Florida alone does not implicitly
include the separately selectable Miami/Miami-Dade corpora. KZ includes AIFC,
but `extended.jurisdiction_code` preserves that distinct legal regime.
Full text and chunks are prepared before publication, not generated on demand.

## Architecture

- `api/service.py`
  - FastAPI assembly, REST routes, MCP mount, A2A mount
- `api/agent.py`
  - agent prompts, tool registration, transport-facing orchestration
- `lib/arxiv.py`
  - arXiv retrieval and markdown support
- `lib/pubmed.py`
  - PubMed retrieval and markdown support
- `lib/policy.py`
  - policy retrieval and metadata/markdown support
- `lib/llm.py`
  - OpenAI Responses API agent loop, tool execution, and provider calls
- `lib/prompts.py`
  - shared system/refine prompt builders
- `lib/ocr.py`
  - shared OCR provider integration
- `lib/reranker.py`
  - rerank provider integration

## Configuration

Use the repository root `.env` file. Start from:

- [.env.example](../.env.example)
- [sample.env](../sample.env)

Minimum practical configuration:

- PostgreSQL connection
- Azure OpenAI / OpenAI-compatible deployment
- A fast Azure OpenAI deployment for refine calls
- S3-compatible storage for markdown cache
- Google Discovery Engine credentials for the reranker

Optional:

- Preview-specific S3 bucket / endpoint overrides

The API validates reranker credentials during startup and exits immediately if
they are missing or invalid. It also validates the required `ii42_query` API
and all II42 indexes on every configured read node, so a mixed or half-upgraded read pool fails
before receiving traffic.

Configure `AZURE_OPENAI_DEPLOYMENT` for the main agent model and
`AZURE_OPENAI_DEPLOYMENT_FAST` for lower-cost refine work such as REST and MCP
query expansion. A practical default for the fast deployment is
`gpt-5.4-mini`.

Optionally set `API_PUBLIC_ROOT` to the public API service origin only, for
example `https://commons.kalos.art`. A2A card URLs, MCP URLs, sitemap
locations, and document links append their own paths from that root. If unset,
the service falls back to `http://localhost:${API_SERVER_PORT}` where no
request origin is available.

Set `AUTH_ROOT` to the OAuth/OIDC root. The service derives `/oauth2/auth`,
`/oauth2/token`, issuer, and `/userinfo` from it.

## Running

From the repository root:

```bash
python3 -m api
```

Default local endpoints:

- root: `http://localhost:8081/`
- Swagger UI: `http://localhost:8081/docs`
- ReDoc: `http://localhost:8081/redoc`
- REST base: `http://localhost:8081/api`
- MCP: `http://localhost:8081/api/mcp`
- A2A: `http://localhost:8081/api/a2a/`

## Database ownership

The API assumes the corpus tables already exist in `commons`.

The API verifies the operational tables it owns at startup:

- `commons.agent_sessions`
- `commons.agent_history`
- `commons.agent_tasks`
  - shared A2A task state for multi-replica API deployments
  - task ownership is isolated by authenticated subject, anonymous session,
    or a one-way fingerprint of the caller-provided LLM key
- `commons.user_keys`
- `commons.user_usage`
- `commons.user_usage_limits`
- `commons.sys_cache`

It also relies on shared operational tables created by bootstrap SQL:

- `commons.sys_chunks`
  - used when arXiv or PubMed document analysis needs chunk prep
- `commons.sys_locks`
  - used by upstream gating helpers

The API does not recreate the corpus tables:

- `commons.data_arxiv`
- `commons.data_pubmed`
- `commons.data_policy_ca`
- `commons.data_policy_tx`
- `commons.data_policy_wa`
- related dimension / chunk tables

For the full schema summary, see
[DATABASE.md](../DATABASE.md).

## Behavior notes

- REST and MCP share the same deterministic query/document contract.
- A2A shares the same source modules and tools, but is the conversational
  agent surface rather than a structured RPC surface.
- arXiv and PubMed document analysis may trigger on-the-fly markdown and chunk
  preparation.
- PubMed XML markdown cache misses are concurrency-limited by
  `PUBMED_XML_FETCH_CONCURRENCY` (default `4`) so a page of uncached PMCID
  cards cannot exhaust the API database pool while each request checks rate
  gates and query-cache state.
- Markdown priority hints from search/meta responses are coalesced and written
  in batches. Tune `MARKDOWN_PRIORITY_FLUSH_DELAY_SECONDS` and
  `MARKDOWN_PRIORITY_BATCH_SIZE` only if the default background behavior
  becomes too slow for cache preparation.
- API PostgreSQL pools default to `POSTGRES_POOL_MIN_SIZE=1`,
  `POSTGRES_POOL_MAX_SIZE=32`, and `POSTGRES_POOL_TIMEOUT=30`. The database
  stores II42 semantic generations in shared preload memory, so this pool size
  does not duplicate resident retrieval payloads per connection.
- II42 preload and model residency are database-owned shared-runtime concerns;
  API workers do not load a copy of the model or posting payload per database
  connection.
- policy documents use precomputed chunks and do not expose chunk IDs as a
  public contract.
- The live agent path uses the OpenAI Responses API and can call both local
  tools and provider-native `web_search`.

## Testing

Pure unit coverage:

```bash
pytest -q -m unit
```

End-to-end API coverage with a temporary local server:

```bash
pytest -q -m e2e
```

Live model flow without temporary HTTP server:

```bash
pytest -q -m llm
```

Common entrypoints:

```bash
./scripts/run_api_unit_tests.sh
./scripts/run_api_e2e_smoke.sh
./scripts/run_api_full_flow_tests.sh
./scripts/run_server_integration_tests.sh
```

More test-layer detail lives in
[tests/api/README.md](../tests/api/README.md).

## Legacy note

The repository no longer treats in-place database migrations as part of the
supported API startup flow. Provision the current schema shape directly.
