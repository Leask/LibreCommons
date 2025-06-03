#!/bin/bash
set -e

echo "Loading environment variables from .env file..."
[ -f setenv.sh ] && source setenv.sh || echo "Error :
setenv.sh file not found."

# Set up logging
LOG_FILE="processing_log.txt"
echo "Starting processing at $(date)" > "$LOG_FILE"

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

echo "Processing PDFs..." | tee -a "$LOG_FILE"
python arxivapp.py --batch_size 10 --pdf_only --priority --converter mineru --s3_upload_artifacts converted-250514 2>&1 | tee -a "$LOG_FILE"

echo "Processing completed at $(date)" | tee -a "$LOG_FILE"
