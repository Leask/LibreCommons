#!/bin/bash
set -e

if [ -f "/app/.env" ]; then
  echo "Loading environment variables from /app/.env..."
  export $(grep -v '^#' /app/.env | xargs)
fi

if [ -n "${TAILSCALE_AUTHKEY:-}" ]; then
  echo "Starting Tailscale..."
  tailscaled --tun=userspace-networking --socks5-server=localhost:1055 &

  if [ -z "${TAILSCALE_HOSTNAME:-}" ]; then
    CONTAINER_ID=$(hostname)
    TAILSCALE_HOSTNAME="hamster-worker-${CONTAINER_ID:0:8}"
    echo "Auto-generated Tailscale hostname: $TAILSCALE_HOSTNAME"
  fi

  tailscale up \
    --authkey="$TAILSCALE_AUTHKEY" \
    --hostname="$TAILSCALE_HOSTNAME"
  echo "Tailscale: started successfully"
else
  echo "Tailscale: 'TAILSCALE_AUTHKEY' not provided, skipping setup"
fi

echo "Hamster: starting application..."
exec python __main__.py "$@"
