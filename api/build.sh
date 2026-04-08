#!/bin/bash

docker build \
    -f api/Dockerfile \
    -t us-central1-docker.pkg.dev/backend-alpha-97077/iirepo/ii-commons-api-server:test \
    .
# docker push intelligentinternet/api_server
