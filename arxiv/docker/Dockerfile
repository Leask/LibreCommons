# ---------------------------------------------------------------------------
#   Blackwell-ready image with PyTorch nightly (sm_120) + CUDA 12.8 runtime
# ---------------------------------------------------------------------------

# --- Stage 1: Builder ---
# Use devel for build of xformers from source
FROM nvidia/cuda:12.8.1-devel-ubuntu22.04 AS builder

# Set DEBIAN_FRONTEND globally to avoid interactive prompts
ENV DEBIAN_FRONTEND=noninteractive

# ---- Base system packages (for builder) --------------------------------------------------
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        git \
        build-essential \
        python3-dev \
        python3 \
        python3-pip \
        libssl-dev \
        autoconf \
        automake \
        libtool && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# ---- Python deps (for builder) --------------------
# Step 1: Download PyTorch nightly wheels and all dependencies
RUN python3 -m pip install --upgrade pip && \
    python3 -m pip download --pre \
        --index-url https://download.pytorch.org/whl/nightly/cu128 \
        --destination-directory /pytorch_wheels \
        torch torchvision torchaudio

# Step 2: Install PyTorch from the downloaded wheels
RUN python3 -m pip install --no-index --find-links=/pytorch_wheels torch torchvision torchaudio

# Set the CUDA architectures for xformers compilation
# For a wide assortment of GPUs.. from A100s (8.0) and 3000-series (8.6) onwards..
ENV TORCH_CUDA_ARCH_LIST="8.0;8.6;8.9;9.0;12.0"

# Step 3: Install xformers (built against the installed PyTorch nightly)
#RUN export MAX_JOBS=4 && \
RUN python3 -m pip install wheel ninja && \
    python3 -m pip install --no-binary xformers \
        git+https://github.com/facebookresearch/xformers.git@main#egg=xformers

# Step 4: Create xformers wheel after ensuring PyTorch nightly is in use
RUN python3 -m pip wheel --no-binary xformers \
        git+https://github.com/facebookresearch/xformers.git@main#egg=xformers \
        -w /xformers_wheels

# --- Stage 2: Runtime ---
FROM nvidia/cuda:12.8.1-runtime-ubuntu22.04

# Set DEBIAN_FRONTEND globally to avoid interactive prompts
ENV DEBIAN_FRONTEND=noninteractive

EXPOSE 22

# ---- Base system packages --------------------------------------------------
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        wget git mediainfo build-essential \
        libgl1-mesa-glx libglib2.0-0 \
        openssh-server sudo \
        python3 python3-pip python-is-python3 && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# ---- Tailscale + SSH extras -------------------------------------------------
RUN apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates curl gnupg && \
    curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/focal.gpg | \
        gpg --dearmor -o /usr/share/keyrings/tailscale-archive-keyring.gpg && \
    echo "deb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] \
        https://pkgs.tailscale.com/stable/ubuntu focal main" \
        > /etc/apt/sources.list.d/tailscale.list && \
    apt-get update && \
    apt-get install -y --no-install-recommends tailscale && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# Copy pre-built wheels from the builder stage
COPY --from=builder /pytorch_wheels /pytorch_wheels
COPY --from=builder /xformers_wheels /xformers_wheels

# ---- Python deps --------------------
# Install PyTorch from the copied nightly wheels
RUN python3 -m pip install --upgrade pip && \
    python3 -m pip install --no-index --find-links=/pytorch_wheels \
        torch torchvision torchaudio

# Install the rest of the stack (no --pre, ordinary indexes)
COPY requirements.txt /tmp/requirements.txt
RUN python3 -m pip install --upgrade pip && \
    python3 -m pip install --no-cache-dir -r /tmp/requirements.txt

# Install xformers from the copied wheel
RUN python3 -m pip install --no-index --find-links=/xformers_wheels xformers && \
    rm -rf /pytorch_wheels /xformers_wheels

# ---- Configure magic-pdf for CUDA -------------------------------------------
RUN wget https://github.com/opendatalab/MinerU/raw/master/magic-pdf.template.json -O /root/magic-pdf.json && \
    sed -i 's|cpu|cuda|g' /root/magic-pdf.json

# ---- Application files -----------------------------------------------------
RUN mkdir -p /app
WORKDIR /app

COPY authorized_keys /root/.ssh/authorized_keys
RUN chmod 700 /root/.ssh && chmod 600 /root/.ssh/authorized_keys

COPY ../arxivapp.py ../chunker_base.py ../chunk_utils.py ../embedding_base.py ../s3uploader.py \
     ../gemma_embedding.py ../markitdown_converter.py ../mineru_converter.py ../pdf_manager.py \
     ../mistral_ocr.py ../document_converter_base.py ../pypandoc_converter.py ../app_utils.py \
     ../sentence_chunker.py ../snowflake_siglip2_embedding.py ../utils.py ../db_models.py \
     ../entrypoint.sh ../processloop.sh ../.env ../NOTICE ../GEMMA_TERMS_OF_USE.txt ../setenv.sh \
     ../runconversion.sh ../runembedding.sh /app/

RUN chmod +x /app/entrypoint.sh && \
    chmod +x /app/processloop.sh

RUN echo 'export PATH=/opt/conda/bin:/usr/local/cuda/bin:$PATH' \
    >/etc/profile.d/conda_cuda_path.sh

# ---- Launch ---------------------------------------------------------------
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["/app/runconversion.sh"]
