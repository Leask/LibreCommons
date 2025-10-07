# Retrieval API Server

This project provides a FastAPI-based API server for retrieving documents and related images from a knowledge base using text queries. It leverages a PostgreSQL database utilizing [VectorChord](https://github.com/tensorchord/VectorChord) and [pg_search](https://github.com/paradedb/paradedb/tree/dev/pg_search) for efficient similarity search and connects to a separate model server for generating embeddings. Additionally, it automatically exposes its search functionality through an integrated MCP (Model Context Protocol) server.

## Features

*   Text-based search for relevant documents and images.
*   Configurable search options (e.g., reranking).
*   Integration with PostgreSQL, utilizing [VectorChord](https://github.com/tensorchord/VectorChord) and [pg_search](https://github.com/paradedb/paradedb/tree/dev/pg_search) for vector storage and search.
*   Requires connection to a separate Model Server for generating embeddings.
*   Built with Python and FastAPI, providing interactive API documentation (Swagger UI and ReDoc).
*   Includes a Dockerfile for easy containerization and deployment.
*   Provides an integrated MCP server exposing the search functionality.

## Prerequisites

*   Python 3.12+
*   Access to a PostgreSQL database instance with the `VectorChord` and `pg_search` extensions enabled/installed.
*   Access to a running Model Server (URL specified in configuration).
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

    # URL of the Model Server (for embeddings)
    MODEL_SERVER_URL_BASE="http://your_model_server_host:port"

    # Optional NLTK Proxy (if needed for downloading NLTK data behind a proxy)
    NLTK_PROXY="http://your_proxy_host:port"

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
