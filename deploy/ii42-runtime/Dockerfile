# Temporary, standalone document encoder. No PostgreSQL or Commons service.
FROM pytorch/pytorch:2.9.0-cuda12.8-cudnn9-runtime AS build

ARG ORT_VERSION=1.29.0
ARG ORT_SHA256=4ca594a0da83927befbd73fe020d7f569be151d70bb4fe9741ad405f4882e2ad
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl g++ libicu-dev libjansson-dev libssl-dev \
    && rm -rf /var/lib/apt/lists/*
RUN curl --fail --location --retry 3 \
        "https://github.com/microsoft/onnxruntime/releases/download/v${ORT_VERSION}/onnxruntime-linux-x64-gpu_cuda12-${ORT_VERSION}.tgz" \
        --output /tmp/ort.tgz \
    && echo "${ORT_SHA256}  /tmp/ort.tgz" | sha256sum --check \
    && mkdir /opt/ort \
    && tar -xzf /tmp/ort.tgz --strip-components=1 -C /opt/ort \
    && rm /tmp/ort.tgz
COPY ii42_runtime_server.cc /src/ii42_runtime_server.cc
RUN g++ -std=c++17 -O2 -Wall -Wextra -Wpedantic \
        -I/opt/ort/include /src/ii42_runtime_server.cc \
        -L/opt/ort/lib -Wl,-rpath,/opt/ort/lib \
        -lonnxruntime -ljansson -licui18n -licuuc -lssl -lcrypto -pthread \
        -o /usr/local/bin/ii42-runtime-server

FROM pytorch/pytorch:2.9.0-cuda12.8-cudnn9-runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
        libicu70 libjansson4 libssl3 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /opt/ort/lib /opt/ort/lib
COPY --from=build /usr/local/bin/ii42-runtime-server /usr/local/bin/
RUN python -c "from pathlib import Path; paths = sorted(Path('/opt/conda/lib/python3.11/site-packages/nvidia').glob('*/lib')); Path('/etc/ld.so.conf.d/ii42-cuda.conf').write_text('\\n'.join(map(str, paths)) + '\\n')" \
    && ldconfig
ENV LD_LIBRARY_PATH=/opt/ort/lib:/opt/conda/lib:/usr/local/cuda/lib64
USER 65534:65534
ENTRYPOINT ["/usr/local/bin/ii42-runtime-server"]
