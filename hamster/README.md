# Hamster Service

`hamster` is the long-running ingestion orchestration service for
II-Commons.

It is the active ingestion control loop for II-Commons and preserves the
current business behavior:

- harvest source updates for supported datasets
- run lightweight preprocessing workers where configured
- keep source-specific business logic in the existing domain modules

## Scope

The current runtime splits metadata harvesting from optional downstream
workers. `hamster` owns orchestration responsibilities:

- source selection
- long-running scheduling
- dry-run reporting
- metadata OAI progress
- vector backfill for rows missing embeddings
- markdown cache backfill for rows missing document cache objects

## Current datasets

- `arxiv`
- `pubmed`

## Layout

- `__main__.py`
  - package entrypoint for `python -m hamster`
- `service.py`
  - builds the active ingestion pipeline
- `scheduler.py`
  - long-running control loop
- `reporting.py`
  - dry-run summaries and dataset selection
- `preprocess.py`
  - vector-only preprocessing workers
- `cache.py`
  - markdown cache workers with head-only S3 checks and shared upstream
    rate limiting
- `postprocess.py`
  - markdown-driven section extraction helpers and manual backfill path

`hamster` no longer carries separate compatibility workflow wrappers.
The supported runtime entrypoint is `python -m hamster`.

## Docker

Build the service image from the repository root:

```bash
docker build -f hamster/Dockerfile -t ii-commons-hamster .
```

Run the service with the repository root `.env` mounted or provided:

```bash
docker run --rm --env-file .env ii-commons-hamster
```
