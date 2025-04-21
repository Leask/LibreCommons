#!/bin/bash

echo "Starting SSH server..."
service ssh start

# Generate SSH host keys if they don't exist
if [ ! -f /etc/ssh/ssh_host_rsa_key ]; then
    ssh-keygen -t rsa -f /etc/ssh/ssh_host_rsa_key -N ""
fi

echo "Starting Tailscale..."
CONTAINER_ID=$(hostname)
TIMESTAMP=$(date +%Y%m%d%H%M%S)
TAILSCALE_AUTHKEY="REDACTED_TAILSCALE_AUTH_KEY"
TAILSCALE_HOSTNAME="test-node-${TIMESTAMP}-${CONTAINER_ID:0:8}"
tailscaled --tun=userspace-networking --socks5-server=localhost:1055 &
tailscale up --authkey=$TAILSCALE_AUTHKEY --hostname=$TAILSCALE_HOSTNAME --accept-routes

echo "-------------------------------------------------------------------------"
echo "Waiting for Tailscale to be ready..."
sleep 5
# echo "Tailscale status:"
# tailscale status
ip=$(tailscale ip -4)
echo "Tailscale IP:"
echo $ip

echo "Using Tailscale with SSH:"
echo "ssh root@$ip -i ./id_rsa"
echo "-------------------------------------------------------------------------"
# Uncomment the below lines to be able to execute your script here via CMD ["/app/YOURSCRIPT.sh"] at the bottom of Dockerfile
# Be sure to COPY that script to the container's /app/ directory via the COPY command in Dockerfile
# echo "I'm $(whoami) and I'm here inside a container"
# echo "Executing: $@"
# exec "$@"
echo "Starting Python server..."
python3 /app/server.py
