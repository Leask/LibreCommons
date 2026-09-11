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

These tests do not start the temporary HTTP service.

They call the agent pipeline directly and require real Azure OpenAI /
OpenAI-compatible credentials.

Current file:

- `tests/api/test_agent_send.py`

Run:

```bash
pytest -q -m llm
```

### Convenience scripts

```bash
./scripts/run_api_unit_tests.sh
./scripts/run_api_e2e_smoke.sh
./scripts/run_api_full_flow_tests.sh
./scripts/run_server_integration_tests.sh
```

`run_api_full_flow_tests.sh` keeps both valuable slow layers:

- service-backed `full_flow`
- direct-pipeline `llm`

They overlap in business intent, but not in system boundary coverage.

### A2A scope

`A2A` is now text/task oriented only.

- conversational agent requests go through A2A text
- deterministic search and document APIs live on REST/MCP
- structured A2A `data` parts are rejected on purpose
