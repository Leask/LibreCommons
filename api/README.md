# Retrieval API Service

The API service exposes the current II-Commons retrieval stack through one
FastAPI process with three mounted surfaces:

- REST under `/api`
- MCP under `/mcp`
- A2A under `/a2a`

The service queries the live corpus tables in `commons` directly. It does not
proxy retrieval through a separate search microservice.

## Supported corpora

- arXiv
- PubMed / PMC
- California policy documents

Unified public identifiers:

- `arxiv:<paper_id>`
- `arxiv:doi:<doi>`
- `pubmed:PMC<pmcid>`
- `pubmed:PM<pmid>`
- `policy:us-ca:<uuid>`

## Architecture

- `api/service.py`
  - FastAPI assembly, REST routes, MCP mount, A2A mount
- `api/agent.py`
  - agent prompts, tool registration, transport-facing orchestration
- `lib/arxiv.py`
  - arXiv retrieval and markdown support
- `lib/pubmed.py`
  - PubMed retrieval and markdown support
- `lib/policy_ca.py`
  - policy retrieval and metadata/markdown support
- `lib/ai.py`
  - OpenAI Responses API agent loop, tool execution, embeddings, rerank hooks

## Configuration

Use the repository root `.env` file. Start from:

- [.env.example](/Users/leask/Documents/II/commons-dev/.env.example)
- [sample.env](/Users/leask/Documents/II/commons-dev/sample.env)

Minimum practical configuration:

- PostgreSQL connection
- TEI endpoint
- Azure OpenAI / OpenAI-compatible deployment
- S3-compatible storage for markdown cache
- Google Discovery Engine credentials for the reranker

Optional:

- Preview-specific S3 bucket / endpoint overrides

The API validates reranker credentials during startup and exits immediately if
they are missing or invalid.

## Running

From the repository root:

```bash
python3 -m api
```

Default local endpoints:

- root: `http://localhost:8080/`
- Swagger UI: `http://localhost:8080/docs`
- ReDoc: `http://localhost:8080/redoc`
- REST base: `http://localhost:8080/api`
- MCP: `http://localhost:8080/mcp`
- A2A: `http://localhost:8080/a2a/`

## Database ownership

The API assumes the corpus tables already exist in `commons`.

It auto-creates the operational tables it owns:

- `commons.agent_sessions`
- `commons.agent_history`
- `commons.user_keys`
- `commons.user_usage`
- `commons.user_usage_limits`
- `commons.sys_cache`

It also relies on lazy shared operational tables:

- `commons.sys_chunks`
  - created on demand when arXiv or PubMed document analysis needs chunk prep
- `commons.sys_locks`
  - created lazily by upstream gating helpers

The API does not recreate the corpus tables:

- `commons.data_arxiv`
- `commons.data_pubmed`
- `commons.data_policy_ca`
- related dimension / chunk tables

For the full schema summary, see
[DATABASE.md](/Users/leask/Documents/II/commons-dev/DATABASE.md).

## Behavior notes

- REST, MCP, and A2A share the same source modules and should stay aligned.
- arXiv and PubMed document analysis may trigger on-the-fly markdown and chunk
  preparation.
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
[tests/api/README.md](/Users/leask/Documents/II/commons-dev/tests/api/README.md).

## Legacy note

The repository no longer treats in-place database migrations as part of the
supported API startup flow. Provision the current schema shape directly.
