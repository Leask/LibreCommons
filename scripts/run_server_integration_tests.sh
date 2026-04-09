#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

pytest -q \
    tests/test_basic_apis.py \
    tests/test_query_apis.py \
    tests/test_policy_ca_query_api.py \
    tests/test_policy_ca_a2a_api.py \
    tests/test_policy_ca_a2a_text.py \
    tests/test_server_stability.py
