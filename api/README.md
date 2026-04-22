# Retrieval API Server

This service exposes the II Commons research and policy retrieval stack
through three surfaces mounted on the same FastAPI process:

- REST endpoints under `/api`
- MCP under `/mcp`
- A2A under `/a2a`

It queries three corpora directly from PostgreSQL:

- arXiv
- PubMed
- California policy documents

The service uses [VectorChord](https://github.com/tensorchord/VectorChord)
for vector search, `psql_bm25s` for BM25 search, TEI for embeddings, and
Azure OpenAI / OpenAI-compatible deployments for the live agent path.

## Features

* Text and data access for arXiv, PubMed, and policy documents.
* Unified identifier lookup such as `arxiv:...`, `pubmed:PMC...`, and
  `policy:us-ca:<uuid>`.
* Real REST, MCP, and A2A surfaces backed by the same source modules.
* PostgreSQL-backed hybrid retrieval with vector and BM25 ranking.
* On-the-fly chunk preparation for arXiv and PubMed document analysis.
* Built with Python and FastAPI, with Swagger UI and ReDoc.

## Prerequisites

*   Python 3.14 (system install or virtual environment)
*   Access to a PostgreSQL database instance with the `VectorChord` and `psql_bm25s` extensions enabled/installed.
*   (Optional) Docker for containerized deployment.

## Installation

1.  **Clone the repository:**
    ```bash
    # Stay in the repository root
    pwd
    ```

2.  **Install Python dependencies:**
    ```bash
    pip install -r ../requirements.txt
    ```

    If you are using the Homebrew-provided Python 3.14 (or any system interpreter that already ships packages), prefer:

    ```bash
    python3 -m pip install --user --ignore-installed -r ../requirements.txt
    ```

## Configuration

The server is configured using the shared repository-root `.env` file. Use the
root `.env.example` template.

1.  **Create a `.env` file:**
    ```bash
    cd ..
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

    # Embedding service
    TEI_API="http://127.0.0.1:8084"

    # Azure / OpenAI-compatible chat deployment
    AZURE_OPENAI_ENDPOINT="https://your-resource.openai.azure.com/"
    AZURE_OPENAI_API_KEY="your_api_key"
    AZURE_OPENAI_DEPLOYMENT="gpt-5.4-ii-agent"

    # Unified service port
    API_SERVER_PORT=8080

    # Optional public URL override for the A2A agent card
    API_A2A_CARD_URL=
    ```

All text embeddings are fetched from the configured TEI service. Ensure the
TEI endpoint is reachable before starting the API server because local
embedding backends have been removed.

### Robots.txt

The REST application exposes `GET /robots.txt`, returning a crawler policy tailored for document resources:

```
User-agent: *
Disallow: /
Allow: /$
Allow: /api
Allow: /docs
Allow: /redoc
Allow: /documents
Allow: /openapi.json
Allow: /sitemaps
Allow: /sitemap-index.xml
```

This keeps the API surface private while allowing crawlers to fetch the root
landing page, documentation, API paths, canonical document URLs, and sitemap
entrypoints without enumerating identifiers manually.

### Dynamic sitemaps

The server serves a fully dynamic sitemap tree so you do not have to pre-generate XML files:

* `GET /sitemap-index.xml` — top-level index linking to static pages and dataset-specific sitemap indexes.
* `GET /sitemaps/static.xml` — lists the root site, documentation, and OpenAPI description.
* `GET /sitemaps/{dataset}/index.xml` — dataset-level sitemap index, partitioned by publish year.
* `GET /sitemaps/{dataset}/{year}/index.xml` — year-level sitemap index, partitioned by publish month.
* `GET /sitemaps/{dataset}/{year}/{month}/index.xml` — month-level sitemap index, partitioned by publish day.
* `GET /sitemaps/{dataset}/{year}/{month}/{day}/index.xml` — day-level sitemap index, partitioned into numbered sitemap pages.
* `GET /sitemaps/{dataset}/{year}/{month}/{day}/{page}.xml` — concrete `<urlset>` page for one publish-date bucket, ordered mechanically by dataset identifier.

Set `NEXT_PUBLIC_BASE_URL` if you want sitemap links (and the static sitemap) to point at an external hostname; otherwise the server falls back to the incoming request’s origin.

All datasets use the same date-tree layout. The structural sitemap layers are
generated mechanically from `publish_date` integer ranges rather than by
grouping every populated bucket. `publish_date` is treated uniformly as an
integer `YYYYMMDD` across datasets. Missing month/day components encoded as
`00` are surfaced directly as `/00/` sitemap segments.

### PostgreSQL Cluster Usage

When `POSTGRES_NODES` is defined, the server creates a connection pool per node. The first node in the list is always treated as the primary and is used for every write operation as well as for authentication-related requests. Read-only queries are transparently distributed across the remaining nodes to balance load. If `POSTGRES_NODES` is omitted, the server falls back to the single host specified by `POSTGRES_HOST` and `POSTGRES_PORT`.

## Running the Server

You can run the server directly using Python or via Docker.

### Directly with Python

```bash
python -m api
```

This command starts one FastAPI/Uvicorn process and mounts MCP and A2A
inside the same server.

Key endpoints:

*   REST API base: `http://localhost:{API_SERVER_PORT}/`
*   Interactive API Docs (Swagger): `http://localhost:{API_SERVER_PORT}/docs`
*   ReDoc: `http://localhost:{API_SERVER_PORT}/redoc`
*   MCP endpoint: `http://localhost:{API_SERVER_PORT}/mcp`
*   A2A endpoint: `http://localhost:{API_SERVER_PORT}/a2a/`

### Using Anonymous Guest Sessions

Anonymous visitors can call the protected query endpoints without logging in by relying on the signed session cookie that the API issues automatically. A typical workflow with `curl`:

1. **Obtain a guest session cookie** (saves the cookie to `guest.cookies`):
    ```bash
    curl -i \
      -c guest.cookies \
      -H 'Content-Type: application/json' \
      -d '{"query":"quantum computing","max_results":1,"options":{}}' \
      http://localhost:8080/api/query/arxiv
    ```
    The `Set-Cookie` header in the response contains the anonymous session. Adjust the host/port if you changed `API_SERVER_PORT`.

2. **Reuse the session for subsequent requests**:
    ```bash
    curl \
      -b guest.cookies \
      -H 'Content-Type: application/json' \
      -d '{"query":"graph neural networks","max_results":5,"options":{"rerank":true}}' \
      http://localhost:8080/api/query/arxiv
    ```
    The same cookie can be used for PubMed queries:
    ```bash
    curl \
      -b guest.cookies \
      -H 'Content-Type: application/json' \
      -d '{"query":"type 2 diabetes","max_results":3,"options":{}}' \
      http://localhost:8080/api/query/pubmed
    ```

3. **Reset the guest identity** by deleting `guest.cookies` (or omitting `-b/-c`), forcing the server to mint a new anonymous session on the next request.

Anonymous session lifetime is controlled via environment variables:

* `ANON_SESSION_TTL_SECONDS` — absolute lifetime before the cookie expires (default 24h).
* `ANON_SESSION_IDLE_TIMEOUT_SECONDS` — idle timeout; inactivity beyond this window triggers a new session (default 1h).
* `SESSION_COOKIE_NAME`, `SESSION_COOKIE_SAMESITE`, `SESSION_COOKIE_SECURE`, and `SESSION_COOKIE_MAX_AGE_SECONDS` adjust the cookie’s name and attributes if you need to align with a proxy or different security posture.

### Using Docker

1.  **Build the Docker image:**
    ```bash
    docker build -f api/Dockerfile -t retrieval-api-server .
    ```

2.  **Run the container:**
    Make sure the repository-root `.env` file is configured correctly.
    ```bash
    # Replace 8080 with the PORT specified in your .env if different
    docker run --rm -p 8080:8080 --env-file .env retrieval-api-server
    ```
    This will start the container, and the unified service will be accessible
    on `http://localhost:8080` (or the mapped port) on your host machine.

## MCP Server

The application automatically mounts MCP under `/mcp` on the main API
server. MCP tools expose search, metadata, markdown, and chunk-query
functionality for the supported corpora.
