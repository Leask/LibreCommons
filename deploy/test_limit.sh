#!/usr/bin/env bash
set -euo pipefail

API_DOMAIN="https://commons-dev.ii.inc/api/auth/me"
WEB_DOMAIN="https://commons-dev.ii.inc"

DURATION="10s"
CONCURRENCY=60

echo "=== 压测 API 域名（预期触发 1s 50 请求限速，部分 429） ==="
hey -z $DURATION -c $CONCURRENCY "$API_DOMAIN"

echo
echo "=== 压测 Web 域名（不应触发限速，全部 200） ==="
hey -z $DURATION -c $CONCURRENCY "$WEB_DOMAIN"