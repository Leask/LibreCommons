## API Test Layers

The API suite is intentionally split by boundary, not just by speed.

### Unit

Pure local tests.

- no temporary HTTP service
- no real DB-backed query flow
- no live model dependency

Current files:

- `tests/api/test_imports.py`
- `tests/api/test_a2a_sse.py`
- `tests/api/test_sitemaps_unit.py`
- `tests/api/test_policy_identifier_unit.py`

Run:

```bash
pytest -q -m unit
```

### End-to-End

These tests start a temporary API service through `tests/api/conftest.py`,
bind it to a free local port, and call the real REST, MCP, and A2A surfaces.

They use the real local service assembly and real DB-backed data.

Core smoke:

- `tests/api/test_e2e_smoke.py`

Broader service-backed coverage:

- `tests/api/test_basic_apis.py`
- `tests/api/test_query_rest_e2e.py`
- `tests/api/test_query_mcp_e2e.py`
- `tests/api/test_query_a2a_e2e.py`
- `tests/api/test_a2a_streaming_e2e.py`
- `tests/api/test_policy_query_api.py`
- `tests/api/test_a2a_data_rejected.py`
- `tests/api/test_policy_a2a_text.py`
- `tests/api/test_policy_integration.py`
- `tests/api/test_policy_release_agent_e2e.py` (live two-turn SG/KZ/EU flows)
- `tests/api/test_search_language_e2e.py` (Chinese questions, English paper
  searches, policy original-language exceptions and Chinese replies)
- `tests/api/test_chunks_ready.py`
- `tests/api/test_server_stability.py`

Run smoke only:

```bash
pytest -q tests/api/test_e2e_smoke.py
```

Run all service-backed API coverage:

```bash
pytest -q -m e2e
```

Run the slower business-flow subset:

```bash
pytest -q -m full_flow
```

### LLM

The `llm` marker identifies live model use, not an HTTP boundary. It includes
direct-pipeline tests in `tests/api/test_agent_send.py` and service-backed
two-turn tests in `tests/api/test_policy_release_agent_e2e.py`.
Both require real Azure OpenAI / OpenAI-compatible credentials.

Run:

```bash
pytest -q -m llm
```

### Convenience scripts

```bash
./scripts/run_api_e2e_smoke.sh
pytest -q -m 'full_flow or llm'
```

The marker expression runs both business-flow and live-model coverage once.

### Deployed policy acceptance

To exercise the actual TLS proxy, deployed containers and public contracts:

```bash
python3 scripts/verify_policy_api.py \
    --base-url https://commons.kalos.art \
    --report /tmp/commons-policy-api-report.json \
    --llm
```

This script uses public REST/MCP/A2A clients without direct DB access or
BYOK credentials. It checks all thirteen policy corpus filters, metadata,
case-insensitive IDs, plain/JSON Markdown, REST/MCP result parity, combined
search, invalid inputs and refine/rerank. With `--llm`, it also tests natural
language corpus selection, citation IDs, follow-up document chunks, full
Markdown display, multilingual query terms and stored/streamed answer parity.
It also verifies that Chinese arXiv/PubMed questions produce English search
topics and Chinese answers while the KZ legal-term exception remains usable.
Refine/rerank checks still use the deployed model services without `--llm`.

The JSON report retains answers and tool calls for human relevance review.
These checks establish API behavior, not legal correctness of source metadata.

### A2A scope

`A2A` is now text/task oriented only.

- conversational agent requests go through A2A text
- deterministic search and document APIs live on REST/MCP
- structured A2A `data` parts are rejected on purpose
