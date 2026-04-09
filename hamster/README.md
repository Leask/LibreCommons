# Hamster Service

`hamster` is the long-running ingestion orchestration service for
II-Commons.

It is the active ingestion control loop for II-Commons and preserves the
current business behavior:

- harvest source updates for supported datasets
- run post-processing for newly ingested records
- keep source-specific business logic in the existing domain modules

## Scope

The first migration phase keeps the existing domain logic unchanged.
`hamster` only reorganizes orchestration responsibilities:

- source selection
- long-running scheduling
- dry-run reporting
- preprocess stage progression

## Current datasets

- `arxiv`
- `medpub`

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
  - dataset-stage preprocess orchestration
- `postprocess.py`
  - chunking, section extraction, and embedding writes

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
