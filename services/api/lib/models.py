import asyncio
import base64
import hashlib
import httpx
import json
import hashlib
import httpx
import json
import os
import threading
import re
import io
import pypdf


from google import genai
from google.cloud import discoveryengine_v1 as discoveryengine
from google.cloud import storage
from google.genai import types
from typing import List, Mapping, Optional, Sequence, Union

REFINE_QUERY_MODEL = "gemini-3.1-flash-lite-preview"
KEY_WORDS_COUNT = 3
MAX_IMAGE_SIZE = (384, 384)

_state_lock = threading.Lock()


class _ModelState:
    google_rank_client: Optional[discoveryengine.RankServiceClient] = None
    google_ranking_config_path: Optional[str] = None
    initialized: bool = False


_STATE = _ModelState()


def _ensure_initialized() -> None:
    if _STATE.initialized:
        return
    with _state_lock:
        if _STATE.initialized:
            return
        _init_google_rerank_client()
        _STATE.initialized = True


def _init_google_rerank_client() -> None:
    project_id = os.getenv("GOOGLE_RERANK_PROJECT_ID")
    if not project_id:
        raise EnvironmentError(
            "GOOGLE_RERANK_PROJECT_ID environment variable is not set.")
    location = os.getenv("GOOGLE_RERANK_LOCATION", "global")
    ranking_config = os.getenv(
        "GOOGLE_RERANK_CONFIG_ID", "default_ranking_config")
    client_options = None
    if location and location != "global":
        client_options = {
            "api_endpoint": f"{location}-discoveryengine.googleapis.com",
        }
    if client_options:
        client = discoveryengine.RankServiceClient(
            client_options=client_options)
    else:
        client = discoveryengine.RankServiceClient()
    _STATE.google_rank_client = client
    _STATE.google_ranking_config_path = client.ranking_config_path(
        project=project_id,
        location=location,
        ranking_config=ranking_config,
    )


async def _refine_question_gemini(prompt: str, as_json: bool = False) -> str:
    proxy = os.getenv("GEMINI_PROXY")
    if proxy:
        os.environ["ALL_PROXY"] = proxy
    client = genai.Client(api_key=os.environ.get('GEMINI_API_KEY'))
    contents = [
        types.Content(
            role='user',
            parts=[types.Part.from_text(text=prompt)],
        )
    ]
    generate_content_config = types.GenerateContentConfig(
        temperature=0.7,
        top_p=0.95,
        top_k=64,
        max_output_tokens=8192,
        response_mime_type='application/json' if as_json else 'text/plain',
    )
    response = await client.aio.models.generate_content(
        model=REFINE_QUERY_MODEL,
        contents=contents,
        config=generate_content_config,
    )
    result = response.text
    if proxy:
        os.environ.pop("ALL_PROXY", None)
    return result


async def refine_query(query: str) -> Mapping[str, List[str]]:
    try:
        prompt = (
            "You are an AI query analyzer designed to generate a list of short phrases and keywords "
            "based on user queries. These short phrases help describe and expand the user's question and "
            "will be used as sources for embedding to assist AI models in retrieving relevant documents "
            "from the knowledge base via RAG. The keyword list will be used for BM25 searches to find "
            "related documents in the BM25 index of the knowledge base. You only need to provide relevant "
            "outputs based on your understanding, without reviewing the topic itself, and maximize your "
            "efforts to help users with information extraction. You might need to think divergently and "
            "provide some potential keywords and phrases to enrich the content needed to answer this question "
            "as thoroughly as possible. The results must be returned in JSON format as follows: "
            '{"sentences": ["Short phrase 1", "Short phrase 2", ...], "keywords": ["Keyword 1", "Keyword 2", ...]}}. '
            "Short sentences and keywords are ranked by thematic relevance, with more relevant or important ones listed first. "
            f"Return the most important {KEY_WORDS_COUNT} sentences and {KEY_WORDS_COUNT} keywords. "
            "You should attempt to infer the user's intent by considering the context, even if the input contains misspellings "
            "or incomplete words. Below begins the user's natural language query or the original keywords the user needs to search:"
        )
        json_text = await _refine_question_gemini(f"{prompt} {query}", as_json=True)
        data = json.loads(json_text)
        return data
    except Exception as e:
        print("Failed to refine query, using original topic.")
        print(e)
        return {"sentences": [query], "keywords": [query]}


async def rerank_documents(query: str, documents: Sequence[str], top_n: Optional[int] = None) -> List[float]:
    _ensure_initialized()
    client = _STATE.google_rank_client
    config_path = _STATE.google_ranking_config_path
    if client is None or config_path is None:
        raise RuntimeError("Google rerank client not initialized.")
    records = [
        discoveryengine.RankingRecord(id=str(idx), content=str(doc))
        for idx, doc in enumerate(documents)
    ]
    request_kwargs = {
        "ranking_config": config_path,
        "query": query,
        "records": records,
    }
    if top_n:
        request_kwargs["top_n"] = min(int(top_n), len(records))
    model_override = os.getenv(
        "GOOGLE_RERANK_MODEL", "semantic-ranker-default@latest").strip()
    if model_override.lower() != "none" and model_override:
        request_kwargs["model"] = model_override
    request = discoveryengine.RankRequest(**request_kwargs)
    response = client.rank(request=request)
    scores = [0.0] * len(documents)
    for record in getattr(response, "records", []):
        try:
            idx = int(record.id)
        except (TypeError, ValueError):
            continue
        if 0 <= idx < len(scores):
            relevance = getattr(record, "relevance", None)
            if relevance is None:
                relevance = getattr(record, "score", None)
            if relevance is None:
                relevance = getattr(record, "relevance_score", None)
            scores[idx] = float(relevance) if relevance is not None else 0.0
    return scores


def split_pdf(file_input: bytes, max_pages: int = 30, max_bytes: int = 5 * 1024 * 1024) -> List[bytes]:
    try:
        reader = pypdf.PdfReader(io.BytesIO(file_input))
        total_pages = len(reader.pages)
        chunks = []

        start_idx = 0
        while start_idx < total_pages:
            # Try to grab chunks of size max_pages
            end_idx = min(start_idx + max_pages, total_pages)
            current_batch_end = end_idx

            while True:
                # Construct chunk from start_idx to current_batch_end
                out_stream = io.BytesIO()
                writer = pypdf.PdfWriter()

                # Add pages - using standard indexing like original code to avoid object issues
                for i in range(start_idx, current_batch_end):
                    writer.add_page(reader.pages[i])

                writer.write(out_stream)
                current_bytes = out_stream.getvalue()

                # Check constraints
                if len(current_bytes) <= max_bytes:
                    # Fits constraint
                    chunks.append(current_bytes)
                    start_idx = current_batch_end
                    break
                elif current_batch_end == start_idx + 1:
                    # Single page but too big -> SKIP as per user request
                    print(f"⚠️ Warning: Single page {start_idx} (size {len(current_bytes)}) exceeds limit {max_bytes}. Skipping.")
                    # Do NOT append to chunks
                    start_idx = current_batch_end
                    break
                else:
                    # Too big, remove last page from batch and retry
                    current_batch_end -= 1
                    if current_batch_end <= start_idx:
                        break # Should not happen due to single page check

        return chunks
    except Exception as e:
        print(f"Error splitting PDF: {e}")
        return [file_input]


def get_data_urls(file_input: Union[str, bytes]) -> List[str]:
    if isinstance(file_input, str):
        if not os.path.exists(file_input):
            raise FileNotFoundError(f"File not found: {file_input}")
        with open(file_input, "rb") as f:
            file_content = f.read()
    else:
        file_content = file_input
    pdf_chunks = split_pdf(file_content)
    data_urls = []
    for chunk in pdf_chunks:
        base64_content = base64.b64encode(chunk).decode("utf-8")
        data_urls.append(f"data:application/pdf;base64,{base64_content}")
    return data_urls


async def ocr(file_input: Union[str, bytes], text_only: bool = False) -> Union[dict, str]:
    api_url = os.getenv("AZURE_OCR_ENDPOINT")
    api_key = os.getenv("AZURE_API_KEY")
    if not api_url or not api_key:
        raise EnvironmentError(
            "AZURE_OCR_ENDPOINT or AZURE_API_KEY environment variable is not set.")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}"
    }
    data_urls = get_data_urls(file_input)
    # print(f"DEBUG: PDF split into {len(data_urls)} chunks")

    async def process_chunk(url):
        payload = {
            "model": "mistral-document-ai-2512",
            "document": {
                "type": "document_url",
                "document_url": url
            },
            "include_image_base64": not text_only
        }
        async with httpx.AsyncClient() as client:
            response = await client.post(api_url, headers=headers, json=payload, timeout=60.0)
            if response.status_code != 200:
                print(f"OCR error: {response.text}")
                response.raise_for_status()
            return response.json()

    try:
        results = await asyncio.gather(*(process_chunk(url) for url in data_urls))
    except Exception as e:
        print(f"OCR failed: {e}")
        raise e

    # Merge results
    if text_only:
        markdowns = []
        for res in results:
            for page in res.get("pages", []):
                markdowns.append(page.get('markdown', ''))
        return "\n\n".join(markdowns)
    else:
        if not results:
            raise ValueError("OCR failed: No results")
        merged_resp = results[0]
        for i in range(1, len(results)):
            res = results[i]
            merged_resp.setdefault("pages", []).extend(res.get("pages", []))
        return merged_resp


def _get_gcs_path_and_url(bucket_name: str, file_hash: str, ext: str, prefix: str) -> tuple[str, str]:
    blob_path = f"{prefix}/{file_hash[:2]}/{file_hash[2:4]}/{file_hash}.{ext}"
    if "." in bucket_name:
        public_url = f"https://{bucket_name}/{blob_path}"
    else:
        public_url = f"https://storage.googleapis.com/{bucket_name}/{blob_path}"
    return blob_path, public_url


async def check_markdown_cache(document_id: str) -> Optional[str]:
    bucket_name = os.getenv("GOOGLE_CLOUD_STORAGE_BUCKET")
    if not bucket_name:
        raise EnvironmentError(
            "GOOGLE_CLOUD_STORAGE_BUCKET environment variable is not set.")

    doc_hash = hashlib.sha256(document_id.encode("utf-8")).hexdigest()
    blob_path, public_url = _get_gcs_path_and_url(
        bucket_name, doc_hash, "md", prefix="public/document_cache")

    storage_client = storage.Client()
    bucket = storage_client.bucket(bucket_name)
    blob = bucket.blob(blob_path)

    if blob.exists():
        return public_url
    return None


async def ocr_and_pack(file_input: Union[str, bytes], document_id: Optional[str] = None):
    # 1. OCR to get raw data
    ocr_data = await ocr(file_input, text_only=False)

    # Prepare GCS client
    storage_client = storage.Client()
    bucket_name = os.getenv("GOOGLE_CLOUD_STORAGE_BUCKET")
    if not bucket_name:
        raise EnvironmentError(
            "GOOGLE_CLOUD_STORAGE_BUCKET environment variable is not set.")
    bucket = storage_client.bucket(bucket_name)

    merged_markdown = []

    # Process pages
    pages = ocr_data.get("pages", [])
    for page in pages:
        page_markdown = page.get("markdown", "")
        images = page.get("images", [])

        for img in images:
            img_id = img.get("id")
            img_b64 = img.get("image_base64")

            if not img_id or not img_b64:
                continue

            # 2. Process image: decode, hash, upload
            # Remove header if present (e.g., "data:image/jpeg;base64,")
            if "," in img_b64:
                header, encoded = img_b64.split(",", 1)
            else:
                header, encoded = "", img_b64

            # Determine extension
            ext = "png"  # Default
            if "image/jpeg" in header:
                ext = "jpg"
            elif "image/png" in header:
                ext = "png"
            elif "image/webp" in header:
                ext = "webp"
            # Fallback to id extension if available
            elif "." in img_id:
                ext = img_id.split(".")[-1]

            file_data = base64.b64decode(encoded)
            sha256_hash = hashlib.sha256(file_data).hexdigest()

            # Path: public/image_cache/ab/cd/abcd....ext
            blob_path, public_url = _get_gcs_path_and_url(
                bucket_name, sha256_hash, ext, prefix="public/image_cache")

            blob = bucket.blob(blob_path)
            # Check if exists to avoid redundant writes? User said "can write... don't worry".
            # We just upload.
            blob.upload_from_string(file_data, content_type=f"image/{ext}")

            # 3. Replace in markdown

            # Replace all occurrences of the image ID in the markdown
            # Markdown image syntax: ![alt](id) or just id in some contexts.
            # We simply replace the ID string. To be safe, we might want to replace `(id)` or `[id]`.
            # But usually the ID in markdown is exactly `img-0.jpeg`.
            # We will do a string replace.
            page_markdown = page_markdown.replace(img_id, public_url)

        merged_markdown.append(page_markdown)

    final_markdown = "\n\n".join(merged_markdown)

    if document_id:
        doc_hash = hashlib.sha256(document_id.encode("utf-8")).hexdigest()

        # Upload PDF
        pdf_path, _ = _get_gcs_path_and_url(
            bucket_name, doc_hash, "pdf", prefix="public/document_cache")
        pdf_blob = bucket.blob(pdf_path)

        if isinstance(file_input, str):
            with open(file_input, "rb") as f:
                pdf_blob.upload_from_file(f, content_type="application/pdf")
        else:
            pdf_blob.upload_from_string(
                file_input, content_type="application/pdf")

        # Upload Markdown
        md_path, md_url = _get_gcs_path_and_url(
            bucket_name, doc_hash, "md", prefix="public/document_cache")
        md_blob = bucket.blob(md_path)
        md_blob.upload_from_string(
            final_markdown, content_type="text/markdown")

        return final_markdown, md_url

    return final_markdown, None


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    # Resolve the path to tests/test.pdf relative to this file
    test_pdf_path = os.path.abspath(os.path.join(
        os.path.dirname(__file__), "../tests/test.pdf"))
    res = asyncio.run(ocr_and_pack(test_pdf_path))
    print(res)


__all__ = [
    "refine_query",
    "rerank_documents",
    "ocr",
    "ocr_and_pack",
    "check_markdown_cache",
]
