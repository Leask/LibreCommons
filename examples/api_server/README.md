# Retrieval API Server

This project provides a FastAPI-based API server for retrieving documents and related images from a knowledge base using text queries. It leverages a PostgreSQL database utilizing [VectorChord](https://github.com/tensorchord/VectorChord) and [pg_search](https://github.com/paradedb/paradedb/tree/dev/pg_search) for efficient similarity search, uses a configurable Text Embeddings Inference (TEI) service for embeddings, and bundles the query expansion, reranking, and SigLIP image/text encoders directly inside the API service. Additionally, it automatically exposes its search functionality through an integrated MCP (Model Context Protocol) server.

## Features

*   Text-based search for relevant documents and images.
*   Configurable search options (e.g., reranking).
*   Integration with PostgreSQL, utilizing [VectorChord](https://github.com/tensorchord/VectorChord) and [pg_search](https://github.com/paradedb/paradedb/tree/dev/pg_search) for vector storage and search.
*   Built with Python and FastAPI, providing interactive API documentation (Swagger UI and ReDoc).
*   Includes a Dockerfile for easy containerization and deployment.
*   Provides an integrated MCP server exposing the search functionality.

## Prerequisites

*   Python 3.14 (system install or virtual environment)
*   Access to a PostgreSQL database instance with the `VectorChord` and `pg_search` extensions enabled/installed.
*   (Optional) Docker for containerized deployment.

## Installation

1.  **Clone the repository:**
    ```bash
    # Assuming you are in the root of the main project
    cd examples/api_server
    ```

2.  **Install Python dependencies:**
    ```bash
    pip install -r requirements.txt
    ```

    If you are using the Homebrew-provided Python 3.14 (or any system interpreter that already ships packages), prefer:

    ```bash
    python3 -m pip install --user --ignore-installed -r requirements.txt
    ```

## Configuration

The server is configured using environment variables. A template file `.env.example` is provided.

1.  **Create a `.env` file:**
    ```bash
    cp .env.example .env
    ```

2.  **Edit the `.env` file** with your specific settings:

    ```dotenv
    # PostgreSQL Connection Details
    POSTGRES_HOST="your_postgres_host"
    POSTGRES_PORT="5432" # Or your postgres port
    # Optional: comma-separated host[:port] entries when using a PostgreSQL cluster.
    # When provided, the first node is treated as the primary and is used for all writes.
    # POSTGRES_NODES="10.0.0.10:5432,10.0.0.11:5432,10.0.0.12:5432"
    POSTGRES_USER="your_postgres_user"
    POSTGRES_PASSWORD="your_postgres_password"
    POSTGRES_DB="your_database_name"

    # Optional NLTK Proxy (if needed for downloading NLTK data behind a proxy)
    NLTK_PROXY="http://your_proxy_host:port"

    # Optional: override reranker backend (mirrors former model_server flags)
    # USE_RERANK="google_api"  # valid: google_api, none

    # Port for the API Server
    API_SERVER_PORT=8080
    # Port for the arXiv MCP Server (SSE)
    API_MCP_SERVER_PORT=8081
    # Port for the arXiv A2A server (streaming agent)
    API_A2A_SERVER_PORT=8082
    # Optional public URL override for the arXiv agent card
    API_A2A_CARD_URL=
    # Port for the PubMed MCP server
    API_PUBMED_MCP_SERVER_PORT=8083
    # Port for the PubMed A2A server
    API_PUBMED_A2A_SERVER_PORT=8084
    # Optional public URL override for the PubMed agent card
    API_PUBMED_A2A_CARD_URL=
    ```

    All text embeddings are fetched from the configured TEI service (defaults to `http://127.0.0.1:8084`). Ensure the TEI endpoint is reachable before starting the API server because local embedding backends have been removed.

### Robots.txt

The REST application exposes `GET /robots.txt`, returning a crawler policy tailored for hashed resources:

```
User-agent: *
Disallow: /
Allow: /$
Allow: /docs
Allow: /redoc
Allow: /openapi.json
Allow: /api/pubmed/md/
Allow: /api/arxiv/md/
Allow: /paper/
```

This keeps the API surface private while allowing crawlers to fetch the root landing page, documentation (`/docs`, `/redoc`, `/openapi.json`), PubMed markdown, arXiv markdown, and canonical paper URLs without enumerating individual hashes. If you need broader coverage, serve additional URLs via sitemap files rather than modifying the robots output.

### Dynamic sitemaps

The server serves a fully dynamic sitemap tree so you do not have to pre-generate XML files:

* `GET /sitemap-index.xml` — top-level index linking to static pages and dataset-specific sitemap indexes.
* `GET /sitemaps/static.xml` — lists the root site, documentation, and OpenAPI description.
* `GET /sitemaps/{dataset}/index.xml` — recursive sitemap indexes for `arxiv-md`, `arxiv-paper`, and `pubmed-md`. Pass an optional `prefix` query parameter to navigate deeper into the prefix tree. Every dataset branches on its numeric primary key (`ts_arxiv.id` for both arXiv datasets, `pubmed.ts_pubmed_articles.article_id` for PubMed) even though the URL payloads expand to hashes, paper IDs, or UUIDs.
  * When a prefix resolves to ≤ 1 000 resources (configurable constant in code), the index endpoint short-circuits and returns a `<urlset>` directly so you do not need to follow an extra hop.
* `GET /sitemaps/{dataset}/urls.xml` — returns the concrete URLs for a given dataset prefix (only when an exact identifier matches the prefix). This is mainly used when a prefix fans out to more than 50 000 descendants and the index needs to keep delegating.

Set `NEXT_PUBLIC_BASE_URL` if you want sitemap links (and the static sitemap) to point at an external hostname; otherwise the server falls back to the incoming request’s origin.

Each dataset index enumerates both the `urls.xml` endpoint for the current prefix and its child prefixes (e.g. hex characters for hashes). Crawlers can follow the tree until the prefix resolves to a concrete identifier, ensuring compliance with the 50,000 URL / 50 MB sitemap limits without up-front computation.

### PostgreSQL Cluster Usage

When `POSTGRES_NODES` is defined, the server creates a connection pool per node. The first node in the list is always treated as the primary and is used for every write operation as well as for authentication-related requests. Read-only queries are transparently distributed across the remaining nodes to balance load. If `POSTGRES_NODES` is omitted, the server falls back to the single host specified by `POSTGRES_HOST` and `POSTGRES_PORT`.

## Running the Server

You can run the server directly using Python or via Docker.

### Directly with Python

```bash
python server.py
```

This command starts multiple processes:
1.  The FastAPI/Uvicorn REST server on `API_SERVER_PORT` (default: 8080).
2.  The arXiv MCP server on `API_MCP_SERVER_PORT` (default: `API_SERVER_PORT + 1`).
3.  The arXiv A2A server on `API_A2A_SERVER_PORT` (default: `API_SERVER_PORT + 2`).
4.  The PubMed MCP server on `API_PUBMED_MCP_SERVER_PORT` (default: `API_SERVER_PORT + 3`).
5.  The PubMed A2A server on `API_PUBMED_A2A_SERVER_PORT` (default: `API_SERVER_PORT + 4`).

Key endpoints:

*   REST API base: `http://localhost:{API_SERVER_PORT}/api/v1`
*   Interactive API Docs (Swagger): `http://localhost:{API_SERVER_PORT}/docs`
*   ReDoc: `http://localhost:{API_SERVER_PORT}/redoc`
*   arXiv MCP SSE Endpoint: `http://localhost:{API_MCP_SERVER_PORT}/sse`
*   PubMed MCP SSE Endpoint: `http://localhost:{API_PUBMED_MCP_SERVER_PORT}/sse`

### Using Anonymous Guest Sessions

Anonymous visitors can call the protected query endpoints without logging in by relying on the signed session cookie that the API issues automatically. A typical workflow with `curl`:

1. **Obtain a guest session cookie** (saves the cookie to `guest.cookies`):
    ```bash
    curl -i \
      -c guest.cookies \
      -H 'Content-Type: application/json' \
      -d '{"query":"quantum computing","max_results":1,"options":{}}' \
      http://localhost:8080/api/arxiv/query
    ```
    The `Set-Cookie` header in the response contains the anonymous session. Adjust the host/port if you changed `API_SERVER_PORT`.

2. **Reuse the session for subsequent requests**:
    ```bash
    curl \
      -b guest.cookies \
      -H 'Content-Type: application/json' \
      -d '{"query":"graph neural networks","max_results":5,"options":{"rerank":true}}' \
      http://localhost:8080/api/arxiv/query
    ```
    The same cookie can be used for PubMed queries:
    ```bash
    curl \
      -b guest.cookies \
      -H 'Content-Type: application/json' \
      -d '{"query":"type 2 diabetes","max_results":3,"options":{}}' \
      http://localhost:8080/api/pubmed/query
    ```

3. **Reset the guest identity** by deleting `guest.cookies` (or omitting `-b/-c`), forcing the server to mint a new anonymous session on the next request.

Anonymous session lifetime is controlled via environment variables:

* `ANON_SESSION_TTL_SECONDS` — absolute lifetime before the cookie expires (default 24h).
* `ANON_SESSION_IDLE_TIMEOUT_SECONDS` — idle timeout; inactivity beyond this window triggers a new session (default 1h).
* `SESSION_COOKIE_NAME`, `SESSION_COOKIE_SAMESITE`, `SESSION_COOKIE_SECURE`, and `SESSION_COOKIE_MAX_AGE_SECONDS` adjust the cookie’s name and attributes if you need to align with a proxy or different security posture.

### Using Docker

1.  **Build the Docker image:**
    ```bash
    docker build -t retrieval-api-server .
    ```

2.  **Run the container:**
    Make sure your `.env` file is configured correctly in the `examples/api_server` directory.
    ```bash
    # Replace 8080 with the PORT specified in your .env if different
    docker run --rm -p 8080:8080 --env-file .env retrieval-api-server
    ```
    This will start the container, and the API server will be accessible on `http://localhost:8080` (or the mapped port) on your host machine. The MCP server will run inside the container on port `PORT + 1`.

## MCP Server

The application automatically starts an MCP server that mirrors the functionality of the `/search` API endpoint.

*   **Host:** `0.0.0.0`
*   **Port:** Listens on the port defined by the `RAG_MCP_SERVER_PORT` environment variable, which defaults to `PORT + 1` (e.g., if `PORT` is 18889, MCP runs on 18890).
*   **Tool:** Exposes the search functionality, likely named based on the FastAPI operation ID (`cg_search`). You can connect to this server using an MCP client to utilize the search capabilities programmatically.
