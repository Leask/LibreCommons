import asyncio
import io
import json
import os
import threading
from typing import Iterable, List, Mapping, Optional, Sequence, Tuple

import cv2
import numpy
import requests
import torch
from google import genai
from google.cloud import discoveryengine_v1 as discoveryengine
from google.genai import types
from light_embed import TextEmbedding
from PIL import Image
from transformers import (AutoModel, AutoModelForSequenceClassification,
                          AutoProcessor, AutoTokenizer)

REFINE_QUERY_MODEL = "gemini-2.5-flash-lite"
EMBEDDING_MODEL_NAME = "Snowflake/snowflake-arctic-embed-m-v2.0"
RERANK_MODEL_NAME = "BAAI/bge-reranker-v2-m3"
SIGLIP_MODEL_NAME = "google/siglip2-so400m-patch16-naflex"
JINA_RERANK_API_BASE = "https://api.jina.ai/v1/rerank"
KEY_WORDS_COUNT = 3
MAX_IMAGE_SIZE = (384, 384)

_state_lock = threading.Lock()


class _ModelState:
    device: Optional[torch.device] = None
    embedding_model: Optional[torch.nn.Module] = None
    embedding_model_tokenizer: Optional[AutoTokenizer] = None
    rerank_mode: str = "google_api"
    rerank_model: Optional[torch.nn.Module] = None
    rerank_model_tokenizer: Optional[AutoTokenizer] = None
    google_rank_client: Optional[discoveryengine.RankServiceClient] = None
    google_ranking_config_path: Optional[str] = None
    siglip_model: Optional[torch.nn.Module] = None
    siglip_processor: Optional[AutoProcessor] = None
    siglip_tokenizer: Optional[AutoTokenizer] = None
    jina_api_key: Optional[str] = None
    initialized: bool = False


_STATE = _ModelState()


COLOR_BLACK = (0, 0, 0)
COLOR_WHITE = (255, 255, 255)


def normalize(features):
    if isinstance(features, torch.Tensor):
        tensor = features
    else:
        processed = []
        dtypes = []
        for x in features:
            if isinstance(x, torch.Tensor):
                arr = x.cpu().numpy()
            elif hasattr(x, "tolist"):
                arr = x.tolist()
            elif hasattr(x, "numpy"):
                arr = x.numpy()
            elif hasattr(x, "to_numpy"):
                arr = x.to_numpy()
            else:
                raise TypeError(
                    f"Cannot convert {type(x)} to array. Provide .tolist() or .to_numpy()."
                )
            arr = numpy.array(arr)
            dtypes.append(arr.dtype)
            processed.append(arr)
        if all(dt == numpy.float16 for dt in dtypes):
            target_dtype = numpy.float16
            torch_dtype = torch.float16
        else:
            target_dtype = numpy.float32
            torch_dtype = torch.float32
        processed = [numpy.array(a, dtype=target_dtype) for a in processed]
        tensor = torch.tensor(numpy.stack(processed), dtype=torch_dtype)
    return torch.nn.functional.normalize(tensor, p=2, dim=1).cpu().numpy()


def _get_color(color, channel=3):
    if color is None or color == "BLACK":
        return COLOR_BLACK if channel == 3 else 0
    if color == "WHITE":
        return COLOR_WHITE if channel == 3 else 255
    return color


def _init_image(size, channel=3, color=None, dtype=numpy.uint8):
    img = numpy.zeros((size[1], size[0], channel), dtype)
    img[::] = _get_color(color, channel=channel)
    return img


def _crop_image(img, boundary):
    boundary_top, boundary_bottom, boundary_left, boundary_right = boundary
    original_height, original_width = img.shape[:2]
    return img[
        max(boundary_top, 0):min(boundary_bottom, original_height),
        max(boundary_left, 0):min(boundary_right, original_width),
    ]


def _resize_image(img, size):
    return cv2.resize(img, size, interpolation=cv2.INTER_LANCZOS4)


def reshape_image(
    img,
    crop=None,
    size=None,
    fit=True,
    fill=False,
    keep_ratio=True,
    padding=None,
    place_top_left=False,
    bleeding=False,
    expand=None,
    enhance=None,
):
    if fill:
        fit = False
    if crop is not None:
        img = _crop_image(img, crop)
    original_height, original_width = img.shape[:2]
    if not (
        size is None
        or (
            fit is False
            and original_width <= size[0]
            and original_height <= size[1]
            and not fill
        )
    ):
        width_ratio = size[0] / original_width
        height_ratio = size[1] / original_height
        if keep_ratio:
            if width_ratio > height_ratio if fill else width_ratio < height_ratio:
                scale = size[0] / original_width
            else:
                scale = size[1] / original_height
            new_width = int(original_width * scale)
            new_height = int(original_height * scale)
        else:
            new_width, new_height = size
        if (
            (original_height < new_height or original_width < new_width)
            and enhance is not None
        ):
            img = enhance(img)
        img = _resize_image(img, (new_width, new_height))
        if fill and (new_width != size[0] or new_height != size[1]):
            crop_top = max((new_height - size[1]) // 2, 0)
            crop_left = max((new_width - size[0]) // 2, 0)
            img = _crop_image(
                img,
                (crop_top, crop_top + size[1], crop_left, crop_left + size[0]),
            )

        if padding is not None:
            if padding is True or padding == "BLACK":
                padding = COLOR_BLACK
            elif padding == "WHITE":
                padding = COLOR_WHITE
            delta_w = size[0] - new_width
            delta_h = size[1] - new_height
            if place_top_left:
                delta_top, delta_left = 0, 0
            elif bleeding and crop is not None:
                delta_top = min(
                    int(size[1] * (-crop[0] / (crop[1] - crop[0]))), delta_h
                ) if crop[0] < 0 else 0
                delta_left = 0
            else:
                delta_top, delta_left = delta_h // 2, delta_w // 2
            delta_bottom, delta_right = delta_h - delta_top, delta_w - delta_left
            img = cv2.copyMakeBorder(
                img,
                delta_top,
                delta_bottom,
                delta_left,
                delta_right,
                cv2.BORDER_CONSTANT,
                value=padding,
            )
    if expand is not None:
        original_height, original_width = img.shape[:2]
        exp_top, exp_bottom, exp_left, exp_right, exp_color = expand
        new_img = _init_image(
            size=(original_width + exp_left + exp_right, original_height + exp_top + exp_bottom),
            color=_get_color(exp_color),
        )
        new_img[
            exp_top:exp_top + original_height,
        exp_left:exp_left + original_width] = img
        img = new_img
    return img

def _ensure_initialized() -> None:
    if _STATE.initialized:
        return
    with _state_lock:
        if _STATE.initialized:
            return

        tei_api = (os.getenv("TEI_API") or "").strip()

        device_candidates: List[Tuple[str, torch.device, bool]] = []
        if torch.cuda.is_available():
            device_candidates.append(("cuda", torch.device("cuda"), True))
        if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
            device_candidates.append(("mps", torch.device("mps"), True))
        device_candidates.append(("cpu", torch.device("cpu"), False))

        embedding_model: Optional[object] = None
        embedding_tokenizer: Optional[AutoTokenizer] = None
        embedding_device: Optional[torch.device] = None

        def _preferred_device() -> torch.device:
            for _, candidate, _ in device_candidates:
                if candidate.type != "cpu":
                    return candidate
            return torch.device("cpu")

        if not tei_api:
            text_embed_errors: List[Tuple[str, Exception]] = []
            for name, candidate, _ in device_candidates:
                try:
                    kwargs = {}
                    if candidate.type != "cpu":
                        kwargs["device"] = candidate.type
                    embedding_model = TextEmbedding(EMBEDDING_MODEL_NAME, **kwargs)
                    embedding_tokenizer = None
                    embedding_device = candidate
                    break
                except Exception as exc:
                    text_embed_errors.append((name, exc))

            if embedding_model is None:
                for name, exc in text_embed_errors:
                    print(
                        f"Warning: failed to initialize light_embed on device '{name}': {exc}",
                        flush=True,
                    )
                for name, candidate, use_mem_eff in device_candidates:
                    try:
                        tokenizer = AutoTokenizer.from_pretrained(EMBEDDING_MODEL_NAME)
                        model = AutoModel.from_pretrained(
                            EMBEDDING_MODEL_NAME,
                            add_pooling_layer=False,
                            trust_remote_code=True,
                            use_memory_efficient_attention=use_mem_eff,
                        )
                        model.to(candidate)
                        model.eval()
                        embedding_model = model
                        embedding_tokenizer = tokenizer
                        embedding_device = candidate
                        break
                    except Exception as exc:
                        print(
                            f"Warning: failed to initialize transformers embedding on device '{name}': {exc}",
                            flush=True,
                        )
            if embedding_model is None:
                raise RuntimeError(
                    "Failed to initialize any local embedding model. "
                    "Ensure required model weights are available or configure TEI_API."
                )
        else:
            embedding_model = None
            embedding_tokenizer = None
            embedding_device = _preferred_device()

        state_device = embedding_device or _preferred_device()
        _STATE.device = state_device
        _STATE.embedding_model = embedding_model
        _STATE.embedding_model_tokenizer = embedding_tokenizer

        use_rerank = os.getenv("USE_RERANK", "google_api").lower()
        if use_rerank in ("", "google", "google_api"):
            _STATE.rerank_mode = "google_api"
            _init_google_rerank_client()
        elif use_rerank in ("jina", "jina_api"):
            _STATE.rerank_mode = "jina_api"
            jina_key = os.getenv("JINA_API_KEY")
            if not jina_key:
                raise EnvironmentError("JINA_API_KEY environment variable is not set.")
            _STATE.jina_api_key = jina_key
        elif use_rerank == "local":
            _STATE.rerank_mode = "local"
            _init_local_rerank_model()
        elif use_rerank == "none":
            _STATE.rerank_mode = "none"
        else:
            _STATE.rerank_mode = "google_api"
            _init_google_rerank_client()

        siglip_model = AutoModel.from_pretrained(SIGLIP_MODEL_NAME).to(state_device)
        siglip_processor = AutoProcessor.from_pretrained(SIGLIP_MODEL_NAME)
        siglip_tokenizer = AutoTokenizer.from_pretrained(SIGLIP_MODEL_NAME)

        siglip_model.eval()

        _STATE.siglip_model = siglip_model
        _STATE.siglip_processor = siglip_processor
        _STATE.siglip_tokenizer = siglip_tokenizer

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


def _init_local_rerank_model() -> None:
    device = _STATE.device
    if not device:
        raise RuntimeError("Device not initialized before loading rerank model.")

    attn_implementation = "flash_attention_2"
    if device.type == "cpu":
        attn_implementation = "eager"

    if "bge-reranker-v2-m3" in RERANK_MODEL_NAME:
        tokenizer = AutoTokenizer.from_pretrained(RERANK_MODEL_NAME)
        model = AutoModelForSequenceClassification.from_pretrained(RERANK_MODEL_NAME)
        _STATE.rerank_model_tokenizer = tokenizer
        _STATE.rerank_model = model.to(device)
        _STATE.rerank_model.eval()
        return

    model = AutoModel.from_pretrained(
        RERANK_MODEL_NAME,
        torch_dtype=torch.float16,
        trust_remote_code=True,
        attn_implementation=attn_implementation,
    )
    model.half()
    model.to(device)
    model.eval()
    _STATE.rerank_model = model


def _run_blocking(func, *args, **kwargs):
    return func(*args, **kwargs)


async def _run_in_executor(func, *args, **kwargs):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _run_blocking, func, *args, **kwargs)


def _refine_question_gemini(prompt: str, as_json: bool = False) -> str:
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
    result = ""
    for chunk in client.models.generate_content_stream(
        model=REFINE_QUERY_MODEL,
        contents=contents,
        config=generate_content_config,
    ):
        result += chunk.text or ""

    if proxy:
        os.environ.pop("ALL_PROXY", None)
    return result


def _refine_query_sync(query: str) -> Mapping[str, List[str]]:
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
    json_text = _refine_question_gemini(f"{prompt} {query}", as_json=True)
    data = json.loads(json_text)
    return data


async def refine_query(query: str) -> Mapping[str, List[str]]:
    try:
        return await _run_in_executor(_refine_query_sync, query)
    except Exception:
        return {"sentences": [query], "keywords": [query]}


def _encode_text_embeddings_sync(queries: Sequence[str]) -> List[List[float]]:
    _ensure_initialized()
    model = _STATE.embedding_model
    if model is None:
        raise RuntimeError("Embedding model not initialized.")

    if isinstance(model, TextEmbedding):
        return model.encode(queries).tolist()

    tokenizer = _STATE.embedding_model_tokenizer
    if tokenizer is None:
        raise RuntimeError("Tokenizer missing for embedding model.")

    query_prefix = "query: "
    prefixed = [f"{query_prefix}{item}" for item in queries]
    tokens = tokenizer(
        prefixed,
        padding=True,
        truncation=True,
        return_tensors="pt",
        max_length=8192,
    ).to(_STATE.device)

    with torch.no_grad():
        outputs = model(**tokens)[0][:, 0]
        embeddings = torch.nn.functional.normalize(outputs, p=2, dim=1)
    return embeddings.cpu().tolist()


async def encode_text_embeddings(queries: Sequence[str]) -> List[List[float]]:
    return await _run_in_executor(_encode_text_embeddings_sync, list(queries))


def _siglip_text_embeddings_sync(queries: Sequence[str]) -> List[List[float]]:
    _ensure_initialized()
    tokenizer = _STATE.siglip_tokenizer
    model = _STATE.siglip_model
    if tokenizer is None or model is None:
        raise RuntimeError("SigLIP text components not initialized.")

    normalized_queries = list({q.strip().lower(): q for q in queries}.values())
    inputs = tokenizer(
        normalized_queries,
        padding="max_length",
        truncation=True,
        max_length=64,
        return_tensors="pt",
    ).to(_STATE.device)

    with torch.no_grad():
        text_features = model.get_text_features(**inputs)
    return text_features.cpu().numpy().tolist()


async def encode_siglip_text(queries: Sequence[str]) -> List[List[float]]:
    return await _run_in_executor(_siglip_text_embeddings_sync, list(queries))


def _prepare_images_from_bytes(contents: Sequence[Tuple[str, bytes]]) -> List[Image.Image]:
    images: List[Image.Image] = []
    for name, data in contents:
        try:
            pil_image = Image.open(io.BytesIO(data))
            numpy_img = numpy.array(pil_image.convert("RGB"))
            prepared = reshape_image(numpy_img, size=MAX_IMAGE_SIZE, fit=False)
            images.append(prepared)
        except Exception:
            continue
    return images


def _siglip_image_embeddings_sync(contents: Sequence[Tuple[str, bytes]]) -> List[List[float]]:
    _ensure_initialized()
    processor = _STATE.siglip_processor
    model = _STATE.siglip_model
    if processor is None or model is None:
        raise RuntimeError("SigLIP image components not initialized.")

    images = _prepare_images_from_bytes(contents)
    if not images:
        return []

    inputs = processor(images=images, return_tensors="pt").to(_STATE.device)
    with torch.no_grad():
        image_features = model.get_image_features(**inputs)
    return normalize(image_features).tolist()


async def encode_siglip_image(contents: Sequence[Tuple[str, bytes]]) -> List[List[float]]:
    if not contents:
        return []
    return await _run_in_executor(_siglip_image_embeddings_sync, list(contents))


def _google_rerank_sync(query: str, documents: Sequence[str], top_n: Optional[int]) -> List[float]:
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


def _jina_rerank_sync(query: str, documents: Sequence[str], top_n: Optional[int]) -> List[float]:
    _ensure_initialized()
    api_key = _STATE.jina_api_key or os.getenv("JINA_API_KEY")
    if not api_key:
        raise EnvironmentError("JINA_API_KEY environment variable is not set.")

    docs = [{"text": doc} for doc in documents]
    payload = {
        "model": "jina-reranker-m0",
        "query": query,
        "documents": docs,
    }

    if top_n:
        payload["top_n"] = min(int(top_n), len(docs))

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }

    response = requests.post(JINA_RERANK_API_BASE, json=payload, headers=headers, timeout=30)
    if response.status_code != 200:
        return [0.0] * len(documents)

    resp_json = response.json()
    scores = [0.0] * len(documents)
    for item in resp_json.get("results", []):
        index = item.get("index")
        score = item.get("relevance_score")
        if index is None or score is None:
            continue
        if 0 <= index < len(scores):
            scores[index] = float(score)
    return scores


def _local_rerank_sync(query: str, documents: Sequence[str]) -> List[float]:
    _ensure_initialized()
    model = _STATE.rerank_model
    if model is None:
        raise RuntimeError("Local rerank model not initialized.")

    if "bge-reranker-v2-m3" in RERANK_MODEL_NAME:
        tokenizer = _STATE.rerank_model_tokenizer
        if tokenizer is None:
            raise RuntimeError("Tokenizer missing for local rerank model.")
        pairs = [[query, doc] for doc in documents]
        with torch.no_grad():
            inputs = tokenizer(
                pairs,
                padding=True,
                truncation=True,
                return_tensors="pt",
                max_length=512,
            ).to(_STATE.device)
            outputs = model(**inputs, return_dict=True).logits.view(-1).float()
            scores = torch.sigmoid(outputs).detach().cpu().tolist()
        return scores

    pairs = [[query, doc] for doc in documents]
    scores = model.compute_score(pairs, max_length=8192, doc_type="text")
    return [float(score) for score in scores]


async def rerank_documents(
    query: str,
    documents: Sequence[str],
    top_n: Optional[int] = None,
    reranker: Optional[str] = None,
) -> List[float]:
    mode = (reranker or _STATE.rerank_mode or "google_api").lower()
    if mode in ("google", "google_api"):
        return await _run_in_executor(_google_rerank_sync, query, list(documents), top_n)
    if mode in ("jina", "jina_api"):
        return await _run_in_executor(_jina_rerank_sync, query, list(documents), top_n)
    if mode == "local":
        return await _run_in_executor(_local_rerank_sync, query, list(documents))
    if mode == "none":
        return [0.0] * len(documents)
    return await _run_in_executor(_google_rerank_sync, query, list(documents), top_n)


__all__ = [
    "encode_siglip_image",
    "encode_siglip_text",
    "encode_text_embeddings",
    "refine_query",
    "rerank_documents",
]
