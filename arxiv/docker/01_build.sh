#!/bin/bash
set -e

echo "Building image..."
docker build -t arxiver -f Dockerfile ..
echo "Build successful. To run the container:"
echo "docker run --rm --gpus all arxiver"
docker run --rm arxiver
echo "Cleaning up..."
ids=$(docker ps -a -q --filter ancestor=arxiver) && [ -n "$ids" ] && docker stop $ids && docker rm $ids
echo "Done"
