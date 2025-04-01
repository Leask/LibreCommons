# 📊 dataset-tools

Tools to work with II datasets.

## Current Datasets Progress

| Dataset            | Fetching    | Embedding | Deduplicated | Ready | Merged |
|--------------------|-------------|-----------|--------------|-------|--------|
| cc12m              | Done        | Done      | Done         | ✅    | ✅      |
| cc12m_cleaned      | Done        | Done      | Done         | ✅    | ✅      |
| cc12m_woman        | Done        | Done      | Done         | ✅    | ✅      |
| pd12m              | Done        | Done      | Done         | ✅    | ✅      |
| vintage_450k       | Done        | Done      | Done         | ✅    | ✅      |
| wikipedia_featured | Done        | Done      | Done         | ✅    | ✅      |
| megalith_10m       | Downloading | N/A       | N/A          | ❌    |         |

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

## Docker with Tailscale Support

The Docker container now includes Tailscale support for secure networking. To use it:

### Building the Docker Image

```bash
docker build -t dataset-tools .
```

### Running with Tailscale

To run the container with Tailscale enabled, you need to provide a Tailscale auth key:

```bash
docker run -e TAILSCALE_AUTHKEY=tskey-auth-xxx123456 -e TAILSCALE_HOSTNAME=dataset-worker dataset-tools
```

### Using .env File for Configuration

You can also use a `.env` file to configure Tailscale. Create a `.env` file in your project root:

```
TAILSCALE_AUTHKEY=tskey-auth-xxx123456
TAILSCALE_HOSTNAME=my-custom-hostname
```

Then mount this file into your container:

```bash
docker run -v $(pwd)/.env:/app/.env dataset-tools
```

The entrypoint script will automatically load variables from this file if it exists.

### Required Environment Variables for Tailscale

- `TAILSCALE_AUTHKEY`: Your Tailscale auth key (generate at https://login.tailscale.com/admin/authkeys)
- `TAILSCALE_HOSTNAME` (optional): Custom hostname for this machine in Tailscale network. If not provided, a hostname will be automatically generated based on the container ID.

If the `TAILSCALE_AUTHKEY` is not provided, the container will run without Tailscale enabled.

### Using SOCKS5 Proxy

Tailscale is configured with a SOCKS5 proxy on localhost:1055. You can use this in your application:

```python
import requests

proxies = {
    'http': 'socks5h://localhost:1055',
    'https': 'socks5h://localhost:1055'
}

response = requests.get('https://example.com', proxies=proxies)
```


## Notes:

- Wikipedia benchmark dataset: s3://testing-01/processed_text_datastes/wiki_dataset_enwiki-20250201-pa-ms_processed.jsonl
