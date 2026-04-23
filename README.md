# II-Commons

II-Commons is a backend retrieval and ingestion workspace built around one
shared PostgreSQL schema, one API service, and one ingestion service.

The current production surfaces are:

- REST under `/api`
- MCP under `/mcp`
- A2A under `/a2a`

The current corpora are:

- arXiv
- PubMed / PMC
- California policy documents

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

- [api/README.md](/Users/leask/Documents/II/commons-dev/api/README.md)
- [hamster/README.md](/Users/leask/Documents/II/commons-dev/hamster/README.md)
- [tests/api/README.md](/Users/leask/Documents/II/commons-dev/tests/api/README.md)
- [DATABASE.md](/Users/leask/Documents/II/commons-dev/DATABASE.md)

## Current identifiers

Unified document IDs are part of the public contract:

- `arxiv:<paper_id>`
- `arxiv:doi:<doi>`
- `pubmed:PMC<pmcid>`
- `pubmed:PM<pmid>`
- `policy:us-ca:<uuid>`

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
python3 -m hamster pubmed
```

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
- `commons.data_policy_issuing_body`
- `commons.data_policy_jurisdiction`
- `commons.data_policy_source`

See [DATABASE.md](/Users/leask/Documents/II/commons-dev/DATABASE.md) for the
current table layout and ownership model.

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
  `lib/policy_ca.py`.
- API dispatch stays inside the local process. No external HTTP bridge is used
  between the API layer and source modules.
- REST and MCP must stay behaviorally aligned.
- A2A should stay aligned at the corpus/tool level, but remains the
  conversational agent surface rather than a deterministic RPC layer.
- arXiv and PubMed support on-the-fly markdown and chunk preparation through
  `commons.sys_chunks`.
- Policy chunks are precomputed in `commons.data_policy_ca_chunks`.
- Legacy schema migrations are no longer part of the supported runtime.

## Notes on legacy state

The repository used to carry migration scripts and historical schema notes.
Those are intentionally being removed from the active path.

If you are working from an older database snapshot, do not expect in-place
upgrade scripts inside this repository. The supported path is to provision the
current schema shape directly.
