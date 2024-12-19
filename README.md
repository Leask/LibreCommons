# 📊 dataset-tools

Tools to work with II datasets.

## Installation

```bash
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
$ python run_datasetembed_worker.py
```

Run dataset embedding host:

```bash
$ python run_datasetembed_host.py
```

## Run in Debug Mode

```bash
$ DEBUG=true python run_[WORKFLOW_NAME]_[worker|host].py
```
