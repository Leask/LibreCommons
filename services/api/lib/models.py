import asyncio
import base64
import httpx
import json
import os
import threading

from google import genai
from google.cloud import discoveryengine_v1 as discoveryengine
from google.genai import types
from typing import List, Mapping, Optional, Sequence

REFINE_QUERY_MODEL = "gemini-2.5-flash-lite"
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
        raise EnvironmentError("GOOGLE_RERANK_PROJECT_ID environment variable is not set.")
    location = os.getenv("GOOGLE_RERANK_LOCATION", "global")
    ranking_config = os.getenv("GOOGLE_RERANK_CONFIG_ID", "default_ranking_config")
    client_options = None
    if location and location != "global":
        client_options = {
            "api_endpoint": f"{location}-discoveryengine.googleapis.com",
        }
    if client_options:
        client = discoveryengine.RankServiceClient(client_options=client_options)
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
    client = genai.Client(api_key=os.environ.get("GEMINI_API_KEY"))
    contents = [
        types.Content(
            role="user",
            parts=[types.Part.from_text(text=prompt)],
        )
    ]
    generate_content_config = types.GenerateContentConfig(
        temperature=0.7,
        top_p=0.95,
        top_k=64,
        max_output_tokens=8192,
        response_mime_type="application/json" if as_json else "text/plain",
    )
    response = client.models.generate_content(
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
    except Exception:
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
    model_override = os.getenv("GOOGLE_RERANK_MODEL", "semantic-ranker-default@latest").strip()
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


def get_data_url_from_file(file_path: str) -> str:
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found: {file_path}")
    with open(file_path, "rb") as f:
        file_content = f.read()
    base64_content = base64.b64encode(file_content).decode("utf-8")
    return f"data:application/pdf;base64,{base64_content}"


async def ocr(file_path: str, text_only: bool=False) -> dict:
    api_url = os.getenv("AZURE_OCR_ENDPOINT")
    api_key = os.getenv("AZURE_API_KEY")
    if not api_url or not api_key:
        raise EnvironmentError("AZURE_OCR_ENDPOINT or AZURE_API_KEY environment variable is not set.")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}"
    }
    payload = {
        "model": "mistral-document-ai-2505",
        "document": {
            "type": "document_url",
            "document_url": get_data_url_from_file(file_path)
        },
        "include_image_base64": not text_only
    }
    async with httpx.AsyncClient() as client:
        response = await client.post(api_url, headers=headers, json=payload, timeout=60.0)
        response.raise_for_status()
        obj_resp = response.json()
        if not text_only:
            return obj_resp
        markdown = []
        for page in obj_resp.get("pages", []):
            markdown.append(page.get('markdown', ''))
        return "\n\n".join(markdown)


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    # Resolve the path to tests/test.pdf relative to this file
    test_pdf_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "../tests/test.pdf"))
    if os.path.exists(test_pdf_path):
        x = asyncio.run(ocr(test_pdf_path, text_only=True))
        print(x)
    else:
        print(f"Test file not found at: {test_pdf_path}")


__all__ = [
    "refine_query",
    "rerank_documents",
    "ocr",
]
