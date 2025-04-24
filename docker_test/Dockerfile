# ---------------------------------------------------------------------------
#   Blackwell‑ready image with PyTorch nightly (sm_120) + CUDA 12.8 runtime
# ---------------------------------------------------------------------------
FROM nvidia/cuda:12.8.1-cudnn-runtime-ubuntu22.04
EXPOSE 22

# ---- base system packages --------------------------------------------------
RUN DEBIAN_FRONTEND=noninteractive apt-get update && \
    apt-get install -y --no-install-recommends \
        wget git mediainfo build-essential \
        libgl1-mesa-glx libglib2.0-0 \
        openssh-server sudo \
        python3 python3-pip python-is-python3 && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# ---- Tailscale + SSH extras -------------------------------------------------
RUN DEBIAN_FRONTEND=noninteractive apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates curl gnupg && \
    curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/focal.gpg | \
        gpg --dearmor -o /usr/share/keyrings/tailscale-archive-keyring.gpg && \
    echo "deb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] \
        https://pkgs.tailscale.com/stable/ubuntu focal main" \
        > /etc/apt/sources.list.d/tailscale.list && \
    apt-get update && \
    apt-get install -y --no-install-recommends tailscale && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# ---- Python deps --------------------
#torch / torchvision / torchaudio – nightly cu128
RUN DEBIAN_FRONTEND=noninteractive python3 -m pip install --upgrade pip && \
      python3 -m pip install --pre \
      --index-url https://download.pytorch.org/whl/nightly/cu128 \
      torch torchvision torchaudio

# rest of stack (no --pre, ordinary indexes)
COPY requirements.txt /tmp/requirements.txt
RUN DEBIAN_FRONTEND=noninteractive python3 -m pip install --upgrade pip && \
    python3 -m pip install --no-cache-dir -r /tmp/requirements.txt

# ---- Configure magic-pdf for CUDA -------------------------------------------
RUN DEBIAN_FRONTEND=noninteractive wget https://github.com/opendatalab/MinerU/raw/master/magic-pdf.template.json -O /root/magic-pdf.json && \
    sed -i 's|cpu|cuda|g' /root/magic-pdf.json

# ---- application files -----------------------------------------------------
RUN mkdir -p /app
WORKDIR /app

COPY authorized_keys /root/.ssh/authorized_keys
RUN chmod 700 /root/.ssh && chmod 600 /root/.ssh/authorized_keys

COPY entrypoint.sh setenv.sh /app/
# COPY yourscript.sh /app/

COPY server.py .
COPY entrypoint.sh .

# Make entrypoint script executable
RUN chmod +x /app/entrypoint.sh
# RUN chmod +x /app/yourscript.sh

RUN echo 'export PATH=/opt/conda/bin:/usr/local/cuda/bin:$PATH' \
    >/etc/profile.d/conda_cuda_path.sh

# ---- launch ---------------------------------------------------------------
ENTRYPOINT ["/app/entrypoint.sh"]
# CMD ["/app/yourscript.sh"]
