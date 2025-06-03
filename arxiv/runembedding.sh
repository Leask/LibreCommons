#!/bin/bash
set -e

echo "Loading environment variables from .env file..."
[ -f setenv.sh ] && source setenv.sh || echo "Error :
setenv.sh file not found."

# Set up logging
LOG_FILE="processing_log.txt"
echo "Starting processing at $(date)" > "$LOG_FILE"

echo "Generating embeddings..." | tee -a "$LOG_FILE"
python arxivapp.py --process_converted --batch_size 3 --s3_upload_artifacts converted-250514 2>&1 | tee -a "$LOG_FILE"

echo "Processing completed at $(date)" | tee -a "$LOG_FILE"
