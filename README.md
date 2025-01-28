# 📊 dataset-tools

Tools to work with II datasets.

## Current Datasets Progress

| Dataset       | Fetching    | Embedding  | Deduplicated | Ready |
|---------------|-------------|------------|--------------|-------|
| cc12m         | Done        | Done       | Processing   | ❌    |
| cc12m_cleaned | Done        | Done       | N/A          | ❌    |
| cc12m_woman   | Done        | Done       | N/A          | ❌    |
| PD12M         | Done        | Processing | N/A          | ❌    |
| vintage_450k  | Done        | Done       | N/A          | ❌    |
| wiki_ft       | Done        | Done       | N/A          | ❌    |
| megalith_10m  | Downloading | N/A        | N/A          | ❌    |

## Hatchet Dashboard

https://hatchet.kalos.art/

## Installation

```bash
# apt-get install mediainfo
$ pip install -r requirements.txt
```

## Usage for Dataset Fetching Workflow

Run dataset download workers:

```bash
$ python run_datasetfetch_worker.py
```

Run dataset download host:

```bash
$ python run_datasetfetch_host.py
```

## Usage for Dataset Embedding Workflow

Run dataset embedding workers:

```bash
$ python run_embedding_worker.py
```

Run dataset embedding host:

```bash
$ python run_embedding_host.py
```

## Run in Debug Mode

```bash
$ DEBUG=true python run_[WORKFLOW_NAME]_[worker|host].py
```
