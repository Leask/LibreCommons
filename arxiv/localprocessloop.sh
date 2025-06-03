#!/bin/bash
set -e

# echo "Loading environment variables from .env file..."
# [ -f setenv.sh ] && source setenv.sh || echo "Error :
# setenv.sh file not found."

# # Env vars should be present in .env
# POSTGRES_HOST=
# POSTGRES_PORT=
# POSTGRES_USER=
# POSTGRES_PASSWORD=
# POSTGRES_DB=

# S3_BUCKET=
# S3_ENDPOINT=
# AWS_ACCESS_KEY_ID=
# AWS_SECRET_ACCESS_KEY=

# HF_TOKEN=
# TAILSCALE_AUTHKEY=


# # Start Tailscale if TAILSCALE_AUTHKEY is provided
# if [ -n "$TAILSCALE_AUTHKEY" ]; then
#   echo "Starting Tailscale..."
#   tailscaled --tun=userspace-networking --socks5-server=localhost:1055 &

#   # Set default hostname if not provided
#   if [ -z "$TAILSCALE_HOSTNAME" ]; then
#     # Generate a hostname based on container ID and application name
#     CONTAINER_ID=$(hostname)
#     TAILSCALE_HOSTNAME="dataset-worker-${CONTAINER_ID:0:8}"
#     echo "Auto-generated Tailscale hostname: $TAILSCALE_HOSTNAME"
#   fi

#   # Start Tailscale with appropriate flags
#   tailscale up --authkey=$TAILSCALE_AUTHKEY --hostname=$TAILSCALE_HOSTNAME
#   echo "Tailscale started successfully"
# else
#   echo "TAILSCALE_AUTHKEY not provided, skipping Tailscale setup"
# fi



# Set up logging
LOG_FILE="processing_log.txt"
echo "Starting processing at $(date)" > "$LOG_FILE"

# Number of cycles to run
CYCLES=1



# Configurable parameters for model download
MAX_RETRIES=5
INITIAL_DELAY=5  # Initial delay in seconds
TIMEOUT=600      # Timeout per attempt in seconds (10 minutes)

# Download MinerU models with retries and delay
echo "Downloading MinerU models..." | tee -a "$LOG_FILE"
wget https://github.com/opendatalab/MinerU/raw/master/scripts/download_models_hf.py -O /tmp/download_models_hf.py

# Retry loop for downloading models
for attempt in $(seq 1 $MAX_RETRIES); do
  echo "Download attempt $attempt of $MAX_RETRIES..." | tee -a "$LOG_FILE"
  if timeout $TIMEOUT python /tmp/download_models_hf.py 2>&1 | tee -a "$LOG_FILE"; then
    echo "Download succeeded" | tee -a "$LOG_FILE"
    break
  else
    if [ $attempt -eq $MAX_RETRIES ]; then
      echo "All $MAX_RETRIES download attempts failed, exiting..." | tee -a "$LOG_FILE"
      rm /tmp/download_models_hf.py
      exit 1
    fi
    # Calculate delay with exponential backoff (INITIAL_DELAY * 2^(attempt-1))
    DELAY=$((INITIAL_DELAY * 2 ** (attempt - 1)))
    echo "Download failed, retrying in $DELAY seconds..." | tee -a "$LOG_FILE"
    sleep $DELAY
  fi
done

rm /tmp/download_models_hf.py

for i in $(seq 1 $CYCLES); do
  echo "========== STARTING CYCLE $i of $CYCLES ==========" | tee -a "$LOG_FILE"

  # Step 1: Activate mineru venv and process PDFs
  echo "Processing PDFs..." | tee -a "$LOG_FILE"
  python arxivapp.py --batch_size 5 --pdf_only --priority --converter mineru --s3_upload_artifacts artifacts-dev-250506_01 2>&1 | tee -a "$LOG_FILE"

  # Step 2: Activate Gemma venv and generate embeddings
  echo "Generating embeddings..." | tee -a "$LOG_FILE"
  python arxivapp.py --embed_only --output_dir artifacts --embedded_dir artifacts-embedded --s3_upload_artifacts artifacts-dev-250506_01b 2>&1 | tee -a "$LOG_FILE"

  echo "Cycle $i completed at $(date)" | tee -a "$LOG_FILE"
done

echo "Processing completed at $(date)" | tee -a "$LOG_FILE"
