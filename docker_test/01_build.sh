echo "Building image..."
docker build -t test .
echo "Running container..."
docker run --rm -p 8000:8000 test
echo "Cleaning up..."
ids=$(docker ps -a -q --filter ancestor=test) && [ -n "$ids" ] && docker stop $ids && docker rm $ids
echo "Done"
