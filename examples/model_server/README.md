# Model Server Example

This directory contains an example server responsible for handling model-related tasks, such as reranking and potentially other AI model interactions (like Gemini).


## Dependencies

```bash
$ apt-get update && apt-get install -y libgl1 libglib2.0-0
```

## Configuration

Create a `.env` file in this directory by copying `.env.example`:

```bash
cp .env.example .env
```

Then, fill in the required values in the `.env` file.

### Environment Variables

-   `USE_RERANK`: Optional selector for the reranking backend. Accepted values are `"google_api"` (default), `"jina_api"`, `"local"`, or `"none"`.
-   `GOOGLE_RERANK_PROJECT_ID`: Google Cloud project that hosts your Generative AI App Builder ranking config. Required for the Google reranker.
-   `GOOGLE_RERANK_LOCATION`: Location of the ranking config (for example `global` or `us`). Defaults to `global`.
-   `GOOGLE_RERANK_CONFIG_ID`: Ranking config identifier (for example `default_ranking_config`). Defaults to `default_ranking_config`.
-   `GOOGLE_RERANK_MODEL`: Optional ranking model version (defaults to `semantic-ranker-default@latest`). Set to `none` to leave unset.
-   `JINA_API_KEY`: Your API key for Jina AI services. Required when using `jina_api`.
-   `GEMINI_API_KEY`: Your API key for Google Gemini services. Required for functionalities utilizing Gemini models(for query rewriting).
-   `MODEL_API_PORT`: The port on which this model server will run. Defaults to `8001`.
-   `HF_ENDPOINT`: (Optional) The endpoint URL for accessing Hugging Face models, potentially a mirror. Like `https://hf-mirror.com`.
-   `GEMINI_PROXY`: (Optional) A proxy URL to use for accessing Google Gemini services. Like `http://localhost:2080`.
-   `NLTK_PROXY`: (Optional) A proxy URL to use for accessing NLTK data. Like `http://localhost:2080`.

Authenticate the Google reranker by setting Application Default Credentials (for example, point the `GOOGLE_APPLICATION_CREDENTIALS` environment variable to a service account JSON key with access to Generative AI App Builder).

The `/rerank` endpoint also accepts an optional `reranker` field so callers can choose `"google_api"`, `"jina_api"`, `"local"`, or `"none"` per request. If omitted, the server uses the default configured via `USE_RERANK`.

## Running the Server

```bash
python server.py
```
