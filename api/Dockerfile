FROM python:3.14-slim

WORKDIR /app/api
ENV PYTHONPATH=/app

COPY requirements.txt ./requirements.txt

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libgl1 \
    libglib2.0-0 \
    zlib1g-dev \
    libjpeg-dev \
    libfreetype6-dev \
    libxcb1 \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir -r requirements.txt

COPY api /app/api
COPY lib /app/lib

CMD ["python", "-m", "api"]
