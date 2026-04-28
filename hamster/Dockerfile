FROM python:3.14-slim

WORKDIR /app/hamster
ENV PYTHONPATH=/app
ENV TMPDIR=/app/tmp
ENV NLTK_DATA=/usr/share/nltk_data

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    curl \
    gnupg \
    libgl1 \
    libglib2.0-0 \
    libxcb1 \
    mediainfo \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL https://pkgs.tailscale.com/stable/debian/bookworm.noarmor.gpg \
    | gpg --dearmor -o /usr/share/keyrings/tailscale-archive-keyring.gpg \
    && curl -fsSL \
    https://pkgs.tailscale.com/stable/debian/bookworm.tailscale-keyring.list \
    -o /etc/apt/sources.list.d/tailscale.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends tailscale \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir -r /tmp/requirements.txt

RUN mkdir -p /app/tmp /usr/share/nltk_data \
    && chmod 777 /app/tmp /usr/share/nltk_data \
    && python -m nltk.downloader -d /usr/share/nltk_data punkt_tab

COPY lib /app/lib
COPY hamster /app/hamster

RUN chmod +x /app/hamster/entrypoint.sh

ENTRYPOINT ["/app/hamster/entrypoint.sh"]
