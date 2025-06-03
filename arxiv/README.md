# arXiv PDF Processing and Embedding Generation

**Main application script: `arxivapp.py`**

This tool processes arXiv papers (or other PDF/NXML documents) through two main stages:
1.  **Conversion & Artifact Generation:** Downloads/accesses PDF/NXML files, converts them to Markdown, extracts images, and optionally uploads these artifacts (as a `.tar` file) to S3-compatible storage.
2.  **Embedding Generation:** Downloads artifacts from S3 (if previously uploaded), chunks the text, generates ML embeddings for text chunks and images, and stores these embeddings in a PostgreSQL database.

It can work with individual URLs/local files or process papers in batch by tracking state in a PostgreSQL database.

## Key Features

-   **Multiple Document Converters:** Supports Mistral OCR (API-based), pypandoc, MarkItDown, Mineru, and JATS (for NXML) to convert documents to Markdown.
-   **Image Extraction:** Extracts images from documents.
-   **Semantic Chunking:** Uses SentenceTransformer for intelligent text chunking.
-   **Flexible Embedding Backends:** Supports Gemma 3 and Snowflake/SigLIP2 for generating embeddings.
-   **Database Integration:** Uses PostgreSQL with pgvector for storing document metadata and embeddings.
-   **S3 Integration:** Supports downloading source files from S3 and uploading processed artifacts to S3.
-   **SOCKS5 Proxy Support:** For database and S3 connections.
-   **Memory Optimization:** Strategies to manage resources for large models.
-   **Two-Stage Processing:**
    *   **PDF-only mode (`--pdf_only`):** Converts documents to Markdown and uploads artifacts to S3. Skips embedding.
    *   **Embed-only mode (`--embed_only` or `--process_converted`):** Downloads artifacts and generates embeddings. Skips PDF conversion.

## Setup

### Prerequisites

-   Python 3.9+
-   PyTorch (with CUDA support for GPU acceleration, optional but recommended for performance).
-   PostgreSQL server (version compatible with pgvector, if using database features).
-   Access to S3-compatible object storage (if using S3 features).
-   API keys if using API-based services (e.g., Mistral API).

### Installation

1.  Clone the repository:
    ```bash
    git clone <your_repository_url>
    cd <repository_name>
    ```

2.  Install dependencies:
    ```bash
    pip install -r requirements.txt
    ```
    (It's highly recommended to do this within a Python virtual environment.)

### Configuration

Configuration is primarily managed through environment variables. Create a `.env` file in the project root by copying `.env.example` and customizing it with your settings. The application will automatically load this file if `python-dotenv` is installed and imported (as suggested in `arxivapp.py`).

**Required Environment Variables:**

-   `POSTGRES_HOST`: Your PostgreSQL host.
-   `POSTGRES_PORT`: Your PostgreSQL port (e.g., 5432).
-   `POSTGRES_USER`: Your PostgreSQL username.
-   `POSTGRES_PASSWORD`: Your PostgreSQL password.
-   `POSTGRES_DB`: Your PostgreSQL database name.
-   `S3_ENDPOINT`: Your S3-compatible endpoint URL (e.g., `https://s3.amazonaws.com`).
-   `S3_BUCKET`: Your S3 bucket name.
-   `AWS_ACCESS_KEY_ID`: Your S3 access key ID.
-   `AWS_SECRET_ACCESS_KEY`: Your S3 secret access key.

**Optional Environment Variables:**

-   `MISTRAL_API_KEY`: Your Mistral API key (if using the Mistral converter).
-   `SOCKS_PROXY_HOST`: Host for SOCKS5 proxy for database connections (default: `127.0.0.1`).
-   `SOCKS_PROXY_PORT`: Port for SOCKS5 proxy for database connections (default: `1055`).
-   `S3_USE_SOCKS5`: Set to `true` to enable SOCKS5 proxy for S3 operations.
-   `S3_SOCKS5_PROXY`: Full SOCKS5 proxy URL for S3 (e.g., `socks5h://localhost:1080`).
-   `TAILSCALE_AUTHKEY`: If set, may automatically enable SOCKS5 proxy for database connections (uses `SOCKS_PROXY_HOST` and `SOCKS_PROXY_PORT`).

Refer to the `.env.example` file for a complete template.

## Usage

The main script is `arxivapp.py`. You can see all available options by running:
```bash
python arxivapp.py --help
```

### General Modes of Operation:

1.  **Full Processing (Download, Convert, Embed):**
    This mode typically involves fetching records from the database that are pending processing.
    ```bash
    # Process pending records from the database, up to 100 at a time
    python arxivapp.py --batch_size 100 --s3_upload_artifacts processed_arxiv_papers
    ```
    This will download PDFs, convert them, generate embeddings, store embeddings in the DB, and upload artifacts to the `processed_arxiv_papers` directory in your S3 bucket.

2.  **Mode 1: PDF/NXML to Markdown & S3 Upload (`--pdf_only`):**
    This mode focuses on converting documents and uploading the resulting artifacts (Markdown, images) to S3. It skips embedding generation.
    ```bash
    # Process pending DB records, convert to markdown, and upload artifacts
    python arxivapp.py --batch_size 50 --pdf_only --s3_upload_artifacts converted_documents
    ```
    ```bash
    # Process a single arXiv URL, convert, and upload artifacts
    python arxivapp.py --arxiv_url https://arxiv.org/abs/1706.03762 --pdf_only --s3_upload_artifacts converted_documents
    ```
    ```bash
    # Process a local NXML file, convert, and upload artifacts
    python arxivapp.py --local_file path/to/document.nxml --pdf_only --s3_upload_artifacts converted_documents
    ```

3.  **Mode 2: Artifact Download & Embedding Generation (`--embed_only` or `--process_converted`):**
    This mode assumes artifacts (Markdown, images) are already generated (e.g., by Mode 1 and stored in S3 or locally). It downloads them if necessary, generates embeddings, and saves them to the database.

    *   Using `--process_converted` (recommended for DB-driven workflow):
        This processes records marked as 'converted' in the database. It expects artifacts to be in S3 at the location specified by `--s3_upload_artifacts`.
        ```bash
        python arxivapp.py --batch_size 20 --process_converted --s3_upload_artifacts converted_documents
        ```

    *   Using `--embed_only` (for local artifact directories):
        This processes local artifact directories (e.g., created by a previous run without S3 upload or downloaded manually).
        ```bash
        # Process local artifacts in the 'artifacts/' directory
        python arxivapp.py --embed_only --output_dir artifacts --embedded_dir artifacts-with-embeddings
        ```

### Processing a Single Document (URL or Local File)

-   **From an arXiv URL:**
    ```bash
    # Full processing (convert and embed) for a single URL
    python arxivapp.py --arxiv_url https://arxiv.org/abs/1706.03762 --output_dir ./single_output --keep_artifacts
    ```
-   **From a local file (PDF or NXML):**
    The `--local_file` option primarily focuses on conversion and saving artifacts locally. Embedding is skipped by default for single local files unless part of a broader `--embed_only` workflow.
    ```bash
    # Convert a local PDF to markdown, artifacts saved in output/artifacts_mydoc
    python arxivapp.py --local_file path/to/mydoc.pdf --output_dir ./output
    ```
    ```bash
    # Convert a local NXML to markdown
    python arxivapp.py --local_file path/to/document.nxml --output_dir ./output --converter jats
    ```

### Key Command-Line Options

-   `--batch_size`: Number of records to process from the database in one run.
-   `--arxiv_url`: URL of a specific arXiv paper to process.
-   `--local_file`: Path to a local PDF or NXML file to process.
-   `--hash_id`: Custom hash ID for the output directory (used with `--arxiv_url` or `--local_file`).
-   `--converter`: Choose the PDF/NXML to Markdown converter (`mistral`, `pypandoc`, `markitdown`, `mineru`, `jats`). Default: `mistral`.
-   `--embedder`: Choose the embedding backend (`gemma3`, `snowflake_siglip2`). Default: `snowflake_siglip2`.
-   `--output_dir`: Base directory for output artifacts (default: `artifacts` or `output` for local files).
-   `--s3_upload_artifacts S3_DIR`: Tar and upload artifact directories to the specified path in your S3 bucket.
-   `--skip_embedding`: Perform conversion but do not generate embeddings.
-   `--pdf_only`: Convert to Markdown and save/upload artifacts. Implies `--skip_embedding` and no model loading. Requires `--s3_upload_artifacts` if DB status is to be 'converted'.
-   `--embed_only`: Generate embeddings from existing local artifact directories. Skips PDF conversion.
-   `--process_converted`: Process records from the DB in 'converted' state (downloads artifacts from S3 and generates embeddings).
-   `--text_only`: Use only text content (no images) for embedding.
-   `--keep_artifacts`: Do not delete artifact directories after successful processing and S3 upload (if applicable).
-   `--sentence_chunker_on_gpu`: Run SentenceTransformer on GPU (default is CPU).
-   `--no_preload_model`: Do not preload embedding models at startup.
-   `--socks5`: Enable SOCKS5 proxy for database connections (uses `SOCKS_PROXY_HOST`/`SOCKS_PROXY_PORT` env vars).
-   `--category CATEGORY`: Filter database records by a specific arXiv category (e.g., `cs.LG`).
-   `--priority`: Process records from the database with priority < 500.

## Memory Management

The application implements several memory optimization strategies:
1.  **Default CPU for SentenceTransformer**: SentenceTransformer runs on CPU by default to conserve GPU VRAM for the primary embedding model. Use `--sentence_chunker_on_gpu` for GPU acceleration if VRAM allows.
2.  **Persistent Model Loading**: Embedding models (and Mineru converter models) are loaded once and reused to avoid overhead, unless `--no_preload_model` is specified.
3.  **Text Chunking**: Documents are chunked before embedding.
4.  **Resource Cleanup**: Explicitly deletes models and clears CUDA cache when appropriate.

## Converters

-   **`mistral`** (default): Uses Mistral AI API for OCR and layout analysis. Requires `MISTRAL_API_KEY`.
-   **`pypandoc`**: Local conversion using `pdf2docx` and `pypandoc`.
-   **`markitdown`**: Local conversion using the `markitdown` library.
-   **`mineru`**: Local conversion using the `magic_pdf` (Mineru) library. Often good for complex layouts.
-   **`jats`**: For processing NXML/JATS XML files.

## Output Structure

For each processed paper, artifacts are typically saved in a directory named `artifacts_<hash_id>` within the specified `--output_dir`.
```
<output_dir>/
└── artifacts_<hash_id>/
    ├── markdown_[converter_type].md     # Extracted text in Markdown
    ├── [converter_type]_converter.json  # Raw response from the converter (if applicable)
    ├── img-*.jpeg                       # Extracted images (original names/formats may vary)
    ├── resized_for_embedding/           # Images resized for the embedding model (if applicable)
    │   └── ...
    ├── embedding_input_structure.html   # HTML representation of content prepared for embedding
    ├── embedding_[embedder_type].pt     # PyTorch tensor(s) of the generated embedding(s)
    └── meta.json                        # Metadata about the paper (source_id, title, url) for embed-only mode
```
If `--s3_upload_artifacts` is used, this directory (excluding the embedding itself if generated in the same run) is tarred and uploaded to S3. If `--keep_artifacts` is not set, this local directory might be cleaned up after successful S3 upload or embedding.

## License

This project is licensed under the [Your Chosen License Name] - see the `LICENSE` file for details.
(Example: MIT License, Apache License 2.0)

## Contributing

Contributions are welcome! Please feel free to submit a pull request or open an issue.
(Outline any specific contribution guidelines if you have them).
