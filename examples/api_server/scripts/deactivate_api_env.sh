#!/usr/bin/env bash
# Source this helper to leave the api_server virtualenv quickly.
if ! return 0 2>/dev/null; then
  echo 'Please source this helper: source deactivate_api'
  exit 1
fi

if [ -z "$VIRTUAL_ENV" ]; then
  echo 'api_server venv is not active.'
  return 0
fi

deactivate
