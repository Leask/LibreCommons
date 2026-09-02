#!/usr/bin/env bash
set -euo pipefail

deploy_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$deploy_dir"

# The canonical stack is II42-only.  --remove-orphans also removes any TEI
# container left behind by a deployment from before the II42 migration.
sudo docker compose up -d --build --force-recreate --remove-orphans
