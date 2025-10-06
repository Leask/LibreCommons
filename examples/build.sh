#!/bin/sh

VERSION=$(git rev-parse HEAD)


echo "Building frontend Docker image..."
docker build -t us-central1-docker.pkg.dev/backend-alpha-97077/iirepo/ii-commons-frontend-server:$VERSION ./demosite_arxiv
if [ $? -eq 0 ]; then
        echo "Frontend image built successfully. Pushing to registry..."
        docker push us-central1-docker.pkg.dev/backend-alpha-97077/iirepo/ii-commons-frontend-server:$VERSION
else
        echo "Frontend image build failed!" >&2
        exit 1
fi

echo "Building backend Docker image..."
docker build -t us-central1-docker.pkg.dev/backend-alpha-97077/iirepo/ii-commons-api-server:$VERSION ./api_server
if [ $? -eq 0 ]; then
        echo "Backend image built successfully. Pushing to registry..."
        docker push us-central1-docker.pkg.dev/backend-alpha-97077/iirepo/ii-commons-api-server:$VERSION
else
        echo "Backend image build failed!" >&2
        exit 1
fi

echo "Building model server Docker image..."
docker build -t us-central1-docker.pkg.dev/backend-alpha-97077/iirepo/ii-commons-model-server:$VERSION ./model_server
if [ $? -eq 0 ]; then
        echo "Model server image built successfully. Pushing to registry..."
        docker push us-central1-docker.pkg.dev/backend-alpha-97077/iirepo/ii-commons-model-server:$VERSION
else
        echo "Model server image build failed!" >&2
        exit 1
fi