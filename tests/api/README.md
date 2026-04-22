## API Test Layers

The API suite now has two primary layers plus an optional live-model layer.

### Unit

Pure local tests with no temporary server, no real DB query, and no live model.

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
bind it to a free local port, and hit the real REST, MCP, and A2A surfaces.
They use real DB-backed data. The slower business-flow subset is marked
`full_flow`.

Curated smoke coverage:
- `tests/api/test_e2e_smoke.py`

Broader API/server coverage:
- `tests/api/test_basic_apis.py`
- `tests/api/test_query_rest_e2e.py`
- `tests/api/test_query_mcp_e2e.py`
- `tests/api/test_query_a2a_e2e.py`
- `tests/api/test_policy_ca_query_api.py`
- `tests/api/test_policy_ca_a2a_api.py`
- `tests/api/test_policy_ca_a2a_text.py`
- `tests/api/test_policy_ca_integration.py`
- `tests/api/test_chunks_ready.py`
- `tests/api/test_server_stability.py`

Run smoke only:

```bash
pytest -q tests/api/test_e2e_smoke.py
```

Run all API end-to-end tests:

```bash
pytest -q -m e2e
```

Run only the slower service-backed business-flow coverage:

```bash
pytest -q -m full_flow
```

### Live Model Flow

These tests do not start the temporary HTTP service. They call the agent
pipeline directly and require a real Azure/OpenAI key.

Current file:
- `tests/api/test_agent_send.py`

Run:

```bash
pytest -q -m live_llm
```

The convenience script `scripts/run_api_full_flow_tests.sh` runs both layers:
the service-backed `full_flow` tests and the direct `live_llm` tests.

## Current Naming Notes

- `tests/api/test_policy_ca_integration.py` is DB-backed integration coverage.
  It used to be misnamed as a unit test.
- Query-path coverage is now split by transport:
  `test_query_rest_e2e.py`, `test_query_mcp_e2e.py`,
  `test_query_a2a_e2e.py`.
