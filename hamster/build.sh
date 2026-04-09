#!/bin/bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE_TAG="${1:-ii-commons-hamster}"

docker build \
    -f "$ROOT_DIR/hamster/Dockerfile" \
    -t "$IMAGE_TAG" \
    "$ROOT_DIR"
