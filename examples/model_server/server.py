from utils import normalize, reshape_image
from transformers import (AutoModel, AutoModelForSequenceClassification,
                          AutoProcessor, AutoTokenizer)
from pydantic import BaseModel
from PIL import Image
from light_embed import TextEmbedding
from google.genai import types
from google.cloud import discoveryengine_v1 as discoveryengine
from google import genai
from fastapi import FastAPI, File, HTTPException, UploadFile
import torch
import requests
import numpy
from typing import List, Optional
from contextlib import asynccontextmanager
import os
import json
import io
from dotenv import load_dotenv

load_dotenv()


refine_query_model = "gemini-2.5-flash-lite"
embedding_model_name = 'Snowflake/snowflake-arctic-embed-m-v2.0'
embedding_model = None
embedding_model_tokenizer = None
# rerank_model_name = 'jinaai/jina-reranker-m0'
rerank_model_name = 'BAAI/bge-reranker-v2-m3'
rerank_model_tokenizer = None
rerank_model = None
siglip_model_name = "google/siglip2-so400m-patch16-naflex"
siglip_tokenizer = None
siglip_model = None
siglip_processor = None
device = None

JINA_RERANK_API_BASE = 'https://api.jina.ai/v1/rerank'
USE_RERANK = os.getenv("USE_RERANK")
USE_RERANK = USE_RERANK.lower() if USE_RERANK else "google_api"
if USE_RERANK in ("google", "google_api", ""):
    USE_RERANK = "google_api"
elif USE_RERANK in ("jina", "jina_api"):
    USE_RERANK = "jina_api"
JINA_API_KEY = os.getenv("JINA_API_KEY")
GOOGLE_RERANK_PROJECT_ID = os.getenv("GOOGLE_RERANK_PROJECT_ID")
GOOGLE_RERANK_LOCATION = os.getenv("GOOGLE_RERANK_LOCATION", "global")
GOOGLE_RERANK_CONFIG_ID = os.getenv(
    "GOOGLE_RERANK_CONFIG_ID", "default_ranking_config")
GOOGLE_RERANK_MODEL = os.getenv(
    "GOOGLE_RERANK_MODEL", "semantic-ranker-default@latest")
GOOGLE_RERANK_MODEL = GOOGLE_RERANK_MODEL.strip(
) if GOOGLE_RERANK_MODEL else "semantic-ranker-default@latest"
if GOOGLE_RERANK_MODEL.lower() == "none":
    GOOGLE_RERANK_MODEL = None
google_rank_client = None
google_ranking_config_path = None
KEY_WORDS_COUNT = 3

MAX_IMAGE_SIZE = (384, 384)  # Define MAX_IMAGE_SIZE for prepare_image


def prepare_image(img):  # Expects numpy array
    # reshape_image returns a numpy array, Image.fromarray expects a numpy array
    return Image.fromarray(reshape_image(img, size=MAX_IMAGE_SIZE, fit=False))


def refine_question_gemini(prompt, json=False):
    if os.getenv("GEMINI_PROXY"):
        os.environ["ALL_PROXY"] = os.getenv("GEMINI_PROXY")
    client = genai.Client(
        api_key=os.environ.get("GEMINI_API_KEY"),
    )
    contents = [
        types.Content(
            role="user",
            parts=[types.Part.from_text(text=prompt)],
        ),
    ]
    generate_content_config = types.GenerateContentConfig(
        # temperature=1,
        temperature=0.7,
        top_p=0.95,
        top_k=64,
        max_output_tokens=8192,
        # max_output_tokens=65536,
        response_mime_type="application/json" if json else "text/plain",
    )
    res = ''
    for chunk in client.models.generate_content_stream(
        model=refine_query_model,
        contents=contents,
        config=generate_content_config,
    ):
        res += chunk.text or ''
    if os.getenv("GEMINI_PROXY"):
        os.environ.pop("ALL_PROXY")
    return res


def refine_question(q: str) -> tuple[list[str], list[str]]:  # Make async
    try:
        tp_prompt = f"""You are an AI query analyzer designed to generate a list of short phrases and keywords based on user queries. These short phrases help describe and expand the user's question and will be used as sources for embedding to assist AI models in retrieving relevant documents from the knowledge base via RAG. The keyword list will be used for BM25 searches to find related documents in the BM25 index of the knowledge base. You only need to provide relevant outputs based on your understanding, without reviewing the topic itself, and maximize your efforts to help users with information extraction. You might need to think divergently and provide some potential keywords and phrases to enrich the content needed to answer this question as thoroughly as possible. The results must be returned in JSON format as follows: {{"sentences": ["Short phrase 1", "Short phrase 2", ...], "keywords": ["Keyword 1", "Keyword 2", ...]}}. Short sentences and keywords are ranked by thematic relevance, with more relevant or important ones listed first. Return the most important {KEY_WORDS_COUNT} sentences and {KEY_WORDS_COUNT} keywords. You should attempt to infer the user's intent by considering the context, even if the input contains misspellings or incomplete words. Below begins the user's natural
        language query or the original keywords the user needs to search:"""
        print("> Generating embedding phrases and searching keywords...")
        tp_resp_text = refine_question_gemini(f"{tp_prompt} {q}", json=True)
        tp_resp = json.loads(tp_resp_text)  # Load the JSON string response
        print(f'= Phrases: {", ".join(tp_resp["sentences"])}')
        print(f'= Keywords: {", ".join(tp_resp["keywords"])}')
        return tp_resp
    except Exception as e:
        print(f"Error refining question: {e}")
        # Return empty lists in case of error
        return {"sentences": [q], "keywords": [q]}


def local_jina_rerank(query, documents):
    text_pairs = [[query, doc] for doc in documents]
    return rerank_model.compute_score(text_pairs, max_length=8192, doc_type="text")


def local_bge_rerank(query, documents):
    print("> local bge rerank, docs: ", len(documents))
    sentence_pairs = [[query, doc] for doc in documents]
    with torch.no_grad():
        inputs = rerank_model_tokenizer(
            sentence_pairs, padding=True, truncation=True, return_tensors='pt', max_length=512)
        inputs = inputs.to(device)
        outputs = rerank_model(
            **inputs, return_dict=True).logits.view(-1, ).float()
        scores = torch.sigmoid(outputs).detach().cpu().tolist()
        del inputs
        del outputs
    return scores


def init_google_rerank_client():
    global google_rank_client, google_ranking_config_path
    if google_rank_client and google_ranking_config_path:
        return

    project_id = GOOGLE_RERANK_PROJECT_ID
    if not project_id:
        raise EnvironmentError(
            "GOOGLE_RERANK_PROJECT_ID environment variable is not set.")
    location = GOOGLE_RERANK_LOCATION or "global"
    ranking_config = GOOGLE_RERANK_CONFIG_ID or "default_ranking_config"

    client_options = None
    if location and location != "global":
        client_options = {
            "api_endpoint": f"{location}-discoveryengine.googleapis.com"}

    google_rank_client = discoveryengine.RankServiceClient(
        client_options=client_options) if client_options else discoveryengine.RankServiceClient()
    google_ranking_config_path = google_rank_client.ranking_config_path(
        project=project_id,
        location=location,
        ranking_config=ranking_config,
    )


def google_rerank(query, documents, top_n=None):
    if not documents:
        return []

    init_google_rerank_client()

    records = [
        discoveryengine.RankingRecord(
            id=str(idx),
            content=str(doc),
        )
        for idx, doc in enumerate(documents)
    ]

    request_kwargs = {
        "ranking_config": google_ranking_config_path,
        "query": query,
        "records": records,
    }

    request_kwargs["top_n"] = min(
        int(top_n) if top_n and int(top_n) > 0 else 0,
        len(records)
    )

    if GOOGLE_RERANK_MODEL:
        request_kwargs["model"] = GOOGLE_RERANK_MODEL

    request = discoveryengine.RankRequest(**request_kwargs)
    response = google_rank_client.rank(request=request)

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


def jina_rerank(query, documents, top_n):
    jina_api_key = JINA_API_KEY or os.getenv("JINA_API_KEY")
    if not jina_api_key:
        raise EnvironmentError("JINA_API_KEY environment variable is not set.")

    docs = [{"text": doc} for doc in documents]
    data = {
        "model": "jina-reranker-m0",
        "query": query,
        "documents": docs,
    }

    data["top_n"] = min(
        int(top_n) if top_n and int(top_n) > 0 else 0,
        len(docs)
    )

    headers = {
        'Content-Type': 'application/json',
        'Authorization': f"Bearer {jina_api_key}"
    }

    response = requests.post(JINA_RERANK_API_BASE, json=data, headers=headers)
    if response.status_code == 200:
        resp = response.json()
        scores = [0.0] * len(documents)
        for item in resp.get('results', []):
            index = item.get("index")
            score = item.get("relevance_score")
            if index is None or score is None:
                continue
            if 0 <= index < len(documents):
                scores[index] = float(score)
        return scores

    print("Error:", response.status_code, response.text)
    return [0.0] * len(documents)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        global device, rerank_model, rerank_model_tokenizer, embedding_model, embedding_model_tokenizer, siglip_tokenizer, siglip_model, siglip_processor, args, google_rank_client, google_ranking_config_path, JINA_API_KEY

        use_memory_efficient_attention = True

        if args.cpu_only:
            print('> ⚠️ Force using CPU...')
            device = torch.device('cpu')
            use_memory_efficient_attention = False
        elif torch.cuda.is_available():
            print('> Using CUDA...')
            device = torch.device('cuda')
        elif torch.backends.mps.is_available():
            # https://github.com/pytorch/pytorch/issues/77764
            print('> Using MPS...')
            device = torch.device('mps')
        else:
            print('> ⚠️ Using CPU...')
            use_memory_efficient_attention = False
            device = torch.device('cpu')

        if args.cpu_only:
            print('> ⚙️ Init light-embed...')
            embedding_model = TextEmbedding(embedding_model_name)
        else:
            embedding_model_tokenizer = AutoTokenizer.from_pretrained(
                embedding_model_name)
            embedding_model = AutoModel.from_pretrained(
                embedding_model_name, add_pooling_layer=False, trust_remote_code=True, use_memory_efficient_attention=use_memory_efficient_attention)
            embedding_model.to(device)
            embedding_model.eval()

        if use_memory_efficient_attention:
            attn_implementation = "flash_attention_2"
        else:
            # use eager if you don't have a compatible GPU
            attn_implementation = "eager"
        if USE_RERANK == "google_api":
            print("> Using Google App Builder Rerank API...")
            init_google_rerank_client()
        elif USE_RERANK == "jina_api":
            print("> Using Jina Rerank API...")
            JINA_API_KEY = os.getenv("JINA_API_KEY")
            if not JINA_API_KEY:
                raise EnvironmentError(
                    "JINA_API_KEY environment variable is not set.")
        elif USE_RERANK == "local":
            print("> Using local Rerank model:", rerank_model_name)
            if rerank_model_name.find("bge-reranker-v2-m3") > 0:
                attn_implementation = "sdpa"
                rerank_model_tokenizer = AutoTokenizer.from_pretrained(
                    rerank_model_name)
                rerank_model = AutoModelForSequenceClassification.from_pretrained(
                    rerank_model_name)
            else:
                rerank_model = AutoModel.from_pretrained(
                    rerank_model_name,
                    torch_dtype=torch.float16,
                    trust_remote_code=True,
                    attn_implementation=attn_implementation
                )

            rerank_model.half()
            rerank_model.to(device)
            rerank_model.eval()
            print("> model ready:", rerank_model_name, device)
        elif USE_RERANK == "none":
            print("> rerank disabled.")
        else:
            print(
                f"> Unknown rerank option '{USE_RERANK}', defaulting to Google App Builder rerank.")
            init_google_rerank_client()

        siglip_model = AutoModel.from_pretrained(siglip_model_name).to(device)
        siglip_processor = AutoProcessor.from_pretrained(siglip_model_name)
        siglip_tokenizer = AutoTokenizer.from_pretrained(siglip_model_name)
    except Exception as e:
        print(f"Failed to initialize services: {str(e)}")
        raise e

    yield

    if embedding_model:
        del embedding_model
        embedding_model = None
    if rerank_model:
        del rerank_model
        rerank_model = None
    if siglip_model:
        del siglip_model
        siglip_model = None
    if siglip_processor:
        del siglip_processor
        siglip_processor = None
    if siglip_tokenizer:
        del siglip_tokenizer
        siglip_tokenizer = None
    if google_rank_client:
        google_rank_client = None
    if google_ranking_config_path:
        google_ranking_config_path = None
    print("Models cleaned up.")
    print("Lifespan context manager finished.")

# Initialize FastAPI app
app = FastAPI(
    lifespan=lifespan,
    title="Model Serving API",
    description="API for embedding and reranking",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)


# Define request model
class RefineQueryRequest(BaseModel):
    query: str

    class Config:
        json_schema_extra = {
            "example": {
                "query": "What is the capital of France?"
            }
        }


class EmbeddingRequest(BaseModel):
    queries: List[str]
    prompt_name: Optional[str] = "query"


class RerankRequest(BaseModel):
    query: str
    documents: List[str]
    top_n: Optional[int] = 20
    reranker: Optional[str] = None


class SiglipTextEmbeddingRequest(BaseModel):
    queries: List[str]


class SiglipImageEmbeddingRequest(BaseModel):
    image_urls: List[str]


@app.post("/refine_query")
def refine_query(request: RefineQueryRequest):
    try:
        return refine_question(request.query)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/embedding")
def get_embeddings(request: EmbeddingRequest):
    try:
        if args.cpu_only:
            return embedding_model.encode(request.queries).tolist()
        # Compute embeddings
        query_prefix = 'query: '
        queries_with_prefix = ["{}{}".format(
            query_prefix, i) for i in request.queries]
        query_tokens = embedding_model_tokenizer(
            queries_with_prefix, padding=True, truncation=True, return_tensors='pt', max_length=8192).to(device)

        with torch.no_grad():
            query_embeddings = embedding_model(**query_tokens)[0][:, 0]
            embeddings = embedding_model(**query_tokens)[0][:, 0]
            embeddings = torch.nn.functional.normalize(
                query_embeddings, p=2, dim=1)
        return embeddings.tolist()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/rerank")
def rerank(request: RerankRequest):
    try:
        reranker = (request.reranker or USE_RERANK or "google_api").lower()
        if reranker in ("google", "google_api"):
            return google_rerank(request.query, request.documents, request.top_n)
        if reranker in ("jina", "jina_api"):
            return jina_rerank(request.query, request.documents, request.top_n)
        if reranker == "local":
            if rerank_model is None:
                raise HTTPException(
                    status_code=503, detail="Local rerank model is not initialized. Start the server with USE_RERANK=local.")
            if rerank_model_name.find("bge-reranker-v2-m3") > 0:
                return local_bge_rerank(request.query, request.documents)
            return local_jina_rerank(request.query, request.documents)
        if reranker == "none":
            return [0.0] * len(request.documents)

        # Unknown option defaults to Google reranker
        return google_rerank(request.query, request.documents, request.top_n)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/siglip2/encode_text")
def siglip(request: SiglipTextEmbeddingRequest):
    try:
        global siglip_model, siglip_tokenizer
        queries = list(set([query.strip().lower()
                       for query in request.queries]))
        inputs = siglip_tokenizer(
            queries, padding="max_length", truncation=True, max_length=64, return_tensors='pt'
        ).to(device)
        with torch.no_grad():
            text_features = siglip_model.get_text_features(**inputs)
        return text_features.cpu().numpy().tolist()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/siglip2/encode_image")
async def siglip_encode_image(files: List[UploadFile] = File(...)):
    try:
        global siglip_model, siglip_processor
        images = []
        for file in files:
            try:
                contents = await file.read()
                pil_img = Image.open(io.BytesIO(contents))
                numpy_img = numpy.array(pil_img.convert("RGB"))
                prepared_img = prepare_image(numpy_img)
                images.append(prepared_img)
            except IOError as e:
                print(f"Error opening image file {file.filename}: {e}")
                continue
            except Exception as e:
                print(f"Error processing file {file.filename}: {e}")
                continue

        if not images:
            raise HTTPException(
                status_code=400, detail="No valid images could be processed from the provided files.")

        inputs = siglip_processor(
            images=images, return_tensors="pt").to(device)
        with torch.no_grad():
            image_features = siglip_model.get_image_features(**inputs)

        # NOTICE: normalize siglip embedding, then we can use L2 distance. (L2 is faster than cosine)
        return normalize(image_features).tolist()

    except Exception as e:
        print(f"An error occurred during image encoding: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))


args = None
if __name__ == "__main__":
    import argparse
    import os

    import uvicorn

    parser = argparse.ArgumentParser(description="Model Serving API")
    parser.add_argument(
        "--cpu-only",
        action="store_true",
        help="Force all models to run on CPU, ignoring GPU availability.",
    )
    args = parser.parse_args()
    args.cpu_only = args.cpu_only or os.getenv(
        "CPU_ONLY", "false").lower() == "true"
    port = os.getenv("MODEL_API_PORT", 8001)
    port = int(port)
    uvicorn.run(app, host="0.0.0.0", port=port)
