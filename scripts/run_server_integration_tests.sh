#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

pytest -q \
    tests/api/test_e2e_smoke.py \
    tests/api/test_basic_apis.py \
    tests/api/test_query_rest_e2e.py \
    tests/api/test_query_mcp_e2e.py \
    tests/api/test_query_a2a_e2e.py \
    tests/api/test_policy_ca_query_api.py \
    tests/api/test_policy_ca_a2a_api.py \
    tests/api/test_policy_ca_a2a_text.py \
    tests/api/test_policy_ca_integration.py \
    tests/api/test_chunks_ready.py \
    tests/api/test_server_stability.py
