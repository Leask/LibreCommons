FROM python:3.14-slim

WORKDIR /app
ENV PYTHONPATH=/app

COPY api/requirements.txt ./requirements.txt

RUN apt-get update && apt-get install -y \
    build-essential \
    zlib1g-dev \
    libjpeg-dev \
    libfreetype6-dev \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir -r requirements.txt

COPY api /app/api
COPY lib /app/lib
COPY prompts /app/prompts
COPY models /app/models

CMD ["python", "-m", "api.server"]
