import asyncio
import json
import os
import signal
import traceback
import warnings
from multiprocessing import Process
from typing import Any, Dict, Iterable, List, Optional, Union
from uuid import uuid4

import uvicorn
from dotenv import load_dotenv
from contextlib import asynccontextmanager


def _configure_warning_filters() -> None:
    warnings.filterwarnings(
        "ignore",
        message=".*HTTP_413_REQUEST_ENTITY_TOO_LARGE.*",
        category=DeprecationWarning,
        append=False,
    )
    warnings.filterwarnings(
        "ignore",
        category=DeprecationWarning,
        module=r"websockets\.legacy.*",
        append=False,
    )
    warnings.filterwarnings(
        "ignore",
        category=DeprecationWarning,
        module=r"uvicorn\.protocols\.websockets\.websockets_impl",
        append=False,
    )


load_dotenv()
_configure_warning_filters()

import handler
from handler import (
    # query_wikipedia as _query_wikipedia,
    # query_image as _query_image,
    query_arxiv as _query_arxiv,
    get_arxiv_meta_by_paper_id_or_hash,
    get_arxiv_meta_by_paper_id_or_hash_v2,
    get_arxiv_markdown_by_paper_id_or_hash,
    fetch_arxiv_markdown_by_paper_id_or_hash_for_view,
    get_knowledge_cutoff_date as _get_arxiv_knowledge_cutoff,
    get_pubmed_knowledge_cutoff_date as _get_pubmed_knowledge_cutoff,
    query_pubmed as _query_pubmed,
    get_article_info_by_id as _get_pubmed_article_by_id,
    get_pubmed_article_by_id_v2,
    get_article_markdown_by_id as _get_pubmed_markdown_by_article_id,
    get_session as _get_session,
    get_chat_history as _get_chat_history,
    ArxivAgentExecutor,
    PubMedAgentExecutor,
)
from auth import AuthLevel, AuthManager, setup_auth
from auth.a2a_api_key_middleware import A2ABearerAuthMiddleware
from auth.gemini import GeminiTokenBypassMiddleware
from auth.mcp_api_key_provider import MCPAPIKeyAuthProvider
from auth.usage import UsageLimitExceeded, record_search_usage
with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message=".*HTTP_413_REQUEST_ENTITY_TOO_LARGE.*",
        category=DeprecationWarning,
    )
    from a2a.server.apps import A2AStarletteApplication
    from a2a.server.request_handlers import DefaultRequestHandler
    from a2a.server.tasks import InMemoryTaskStore
    from a2a.types import (
        AgentCapabilities,
        AgentCard,
        AgentSkill,
        HTTPAuthSecurityScheme,
        SecurityScheme,
    )
    from a2a.utils.constants import DEFAULT_RPC_URL

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse
from fastmcp import FastMCP
from handler import ArxivAgentExecutor, PubMedAgentExecutor
from pydantic import BaseModel, ConfigDict
from starlette.middleware.sessions import SessionMiddleware
from handler.sitemaps import (
    DATASETS,
    apply_base_url,
    build_sitemap_index,
    build_urlset,
    dataset_child_characters,
    dataset_exact_lastmod,
    dataset_prefix_values,
    dataset_values,
    get_base_url,
    get_dataset,
    SitemapLocation,
    SitemapUrlEntry,
)

A2A_SECURITY_SCHEME_NAME = "ApiKeyAuth"

REPLAY_AUTH_MODE = os.getenv("REPLAY_AUTH_MODE", "placeholder").lower()
REPLAY_AUTH_PLACEHOLDER = os.getenv("REPLAY_AUTH_PLACEHOLDER", "<REDACTED>")
MAX_REPLAY_BODY_BYTES = int(os.getenv("REPLAY_MAX_BODY_BYTES", "1048576"))
REPLAY_LOG_RESPONSE_BODY = os.getenv(
    "REPLAY_LOG_RESPONSE_BODY", "false"
).lower() == "true"
ENABLE_REPLAY_LOGGING = os.getenv(
    "ENABLE_REPLAY_LOGGING", "false").lower() == "true"

if REPLAY_AUTH_MODE not in {"placeholder", "omit"}:
    warnings.warn(
        f"Unsupported REPLAY_AUTH_MODE '{REPLAY_AUTH_MODE}', defaulting to 'placeholder'."
    )
    REPLAY_AUTH_MODE = "placeholder"


def _shell_escape(value: str) -> str:
    """Escape single quotes for safe shell embedding."""
    if value is None:
        return ""
    return value.replace("'", "'\"'\"'")


def _decode_body_for_logging(body: bytes) -> tuple[str, bool]:
    """Decode request/response body for logging; indicates truncation."""
    if not body:
        return "", False
    truncated = False
    display_bytes = body
    if len(display_bytes) > MAX_REPLAY_BODY_BYTES:
        truncated = True
        display_bytes = display_bytes[:MAX_REPLAY_BODY_BYTES]
    try:
        parsed = json.loads(display_bytes)
        return json.dumps(parsed, indent=2, ensure_ascii=False), truncated
    except Exception:
        try:
            return display_bytes.decode("utf-8"), truncated
        except UnicodeDecodeError:
            return f"<<non-text body ({len(body)} bytes)>>", truncated


def _build_curl_command(
    request: Request,
    body_text: str,
    has_body: bool,
    auth_mode: str,
) -> tuple[str, Optional[str]]:
    header_lines: list[str] = []
    auth_note: Optional[str] = None
    for name, value in request.headers.items():
        lower = name.lower()
        if lower in {"content-length", "accept-encoding"}:
            continue
        if lower == "authorization":
            if auth_mode == "omit":
                auth_note = (
                    "Authorization header omitted; add "
                    "'Authorization: Bearer <token>' if replay requires auth."
                )
                continue
            header_lines.append(
                f"  -H '{name}: {_shell_escape(REPLAY_AUTH_PLACEHOLDER)}'"
            )
            auth_note = (
                f"Replace '{REPLAY_AUTH_PLACEHOLDER}' with a valid bearer token "
                "before replaying."
            )
            continue
        header_lines.append(f"  -H '{name}: {_shell_escape(value)}'")

    lines = [f"curl -X {request.method.upper()} '{str(request.url)}'"]
    lines.extend(header_lines)
    if has_body and body_text:
        lines.append(f"  --data-raw '{_shell_escape(body_text)}'")
    return " \\\n".join(lines), auth_note


def _log_replay(
    request: Request,
    request_body: bytes,
    response_body: Optional[bytes],
    status_code: Optional[int],
    request_id: str,
    *,
    channel: str,
    error: Optional[Exception] = None,
) -> None:
    """Emit replay-friendly logs for incoming/outgoing API traffic."""
    if (
        request.url.path.startswith("/docs")
        or request.url.path.startswith("/redoc")
        or request.url.path.endswith("/openapi.json")
    ):
        return

    body_text, body_truncated = _decode_body_for_logging(request_body)
    curl_command, auth_note = _build_curl_command(
        request,
        body_text,
        bool(request_body),
        REPLAY_AUTH_MODE,
    )

    print(
        f"\n[REPLAY {channel} {request_id}] Incoming {request.method} {request.url.path}",
        flush=True,
    )
    print(curl_command, flush=True)
    if auth_note:
        print(f"[REPLAY {channel} {request_id}] {auth_note}", flush=True)
    if body_truncated:
        print(
            f"[REPLAY {channel} {request_id}] Request body truncated to "
            f"{MAX_REPLAY_BODY_BYTES} bytes for logging.",
            flush=True,
        )

    if error is not None:
        print(
            f"[REPLAY {channel} {request_id}] Handler raised {error.__class__.__name__}: {error}",
            flush=True,
        )
        return

    print(
        f"[REPLAY {channel} {request_id}] Response status {status_code}",
        flush=True,
    )

    if not REPLAY_LOG_RESPONSE_BODY:
        return

    if not response_body:
        print(
            f"[REPLAY {channel} {request_id}] Response body empty.",
            flush=True,
        )
        return

    response_text, response_truncated = _decode_body_for_logging(response_body)
    print(response_text, flush=True)
    if response_truncated:
        print(
            f"[REPLAY {channel} {request_id}] Response body truncated to "
            f"{MAX_REPLAY_BODY_BYTES} bytes for logging.",
            flush=True,
        )


def _install_replay_logging(app, channel: str) -> None:
    if not ENABLE_REPLAY_LOGGING:
        return

    @app.middleware("http")
    async def replay_logging_middleware(request: Request, call_next):
        request_body = await request.body()

        async def receive() -> dict:
            return {"type": "http.request", "body": request_body, "more_body": False}

        request_with_body = Request(request.scope, receive=receive)
        request_id = uuid4().hex[:8]
        try:
            response = await call_next(request_with_body)
        except Exception as exc:
            _log_replay(
                request_with_body,
                request_body,
                None,
                None,
                request_id,
                channel=channel,
                error=exc,
            )
            raise

        response_body = b""
        async for chunk in response.body_iterator:
            response_body += chunk

        _log_replay(
            request_with_body,
            request_body,
            response_body,
            response.status_code,
            request_id,
            channel=channel,
        )

        return Response(
            content=response_body,
            status_code=response.status_code,
            headers=dict(response.headers),
            media_type=response.media_type,
            background=response.background,
        )


def _build_robots_lines() -> list[str]:
    return [
        "User-agent: *",
        "Disallow: /",
        "Allow: /$",
        "Allow: /docs",
        "Allow: /redoc",
        "Allow: /openapi.json",
        "Allow: /api/pubmed/md/",
        "Allow: /api/arxiv/md/",
        "Allow: /paper/",
    ]


def build_a2a_security() -> tuple[dict[str, SecurityScheme], list[dict[str, list[str]]]]:
    scheme = SecurityScheme(
        HTTPAuthSecurityScheme(
            scheme="Bearer",
            bearer_format="II Commons API key",
            description="Present the issued API key via `Authorization: Bearer <api_key>`.",
        )
    )
    return {A2A_SECURITY_SCHEME_NAME: scheme}, [{A2A_SECURITY_SCHEME_NAME: []}]


class TextRequestWiki(BaseModel):
    query: str
    max_results: int = 20
    options: handler.QueryConfigurationWiki = handler.QueryConfigurationWiki()
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "query": "I want to know information about documentaries related to World War II.",
                "max_results": 20,
                "options": {
                    "refine_query": True,
                    "rerank": True,
                    "vector_weight": 0.9,
                    "bm25_weight": 0.1,
                    "search_type": "all",
                },
            }
        }
    )


class TextRequestArxiv(BaseModel):
    query: str
    max_results: int = 20
    options: handler.QueryConfigurationArxiv = handler.QueryConfigurationArxiv()
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "query": "I want to know information about CUDA.",
                "max_results": 20,
                "options": {
                    "refine_query": True,
                    "rerank": True,
                    "refresh": False,
                    "title_bm25_weight": 0.2,
                    "abstract_bm25_weight": 0.1,
                    "introduction_bm25_weight": 0.1,
                    "abstract_vector_weight": 0.2,
                    "introduction_vector_weight": 0.2,
                    "reference_weight": 0.1,
                    "date_weight": 0.1,
                    "categories": ["cs.AI", "cs.LG"],
                    "date_range_start": 198905,
                    "date_range_end": 198907,
                    "refresh": False
                },
            }
        }
    )


class TextRequestPubMed(BaseModel):
    query: str
    max_results: int = 20
    options: handler.QueryConfigurationPubMed = handler.QueryConfigurationPubMed()
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "query": "Latest treatments for type 2 diabetes",
                "max_results": 20,
                "options": {
                    "refine_query": True,
                    "rerank": True,
                    "refresh": False,
                    "title_bm25_weight": 0.2,
                    "abstract_bm25_weight": 0.1,
                    "introduction_bm25_weight": 0.1,
                    "abstract_vector_weight": 0.2,
                    "introduction_vector_weight": 0.2,
                    "reference_weight": 0.1,
                    "date_weight": 0.1,
                    "categories": ["Diabetes", "Metabolism"],
                    "date_range_start": 201901,
                    "date_range_end": 202412,
                },
            }
        }
    )


class SearchWikiResultTextItem(BaseModel):
    score: float
    url: str
    title: str
    text: str


class SearchArxivResultTextItem(BaseModel):
    paper_id: str
    submitter: List[str]
    authors: List[str]
    title: str
    comments: str
    journal_ref: str
    doi: str
    report_no: str
    versions: List[Union[str, Dict]]
    url: str
    license: str
    abstract: str
    categories: List[str]
    citation_count: Union[int, None]
    pub_date_year_month: int
    introduction: str
    hash: str
    title_bm25_score: float
    abstract_bm25_score: float
    introduction_bm25_score: float
    abstract_vector_distance: float
    abstract_vector_similarity: float
    introduction_vector_distance: float
    introduction_vector_similarity: float
    citation_score: float
    date_score: float
    fusion_score: float
    rank_score: float


class ArxivMetaItem(BaseModel):
    id: int
    paper_id: str
    submitter: List[str]
    authors: List[str]
    title: str
    comments: str
    journal_ref: str
    doi: str
    report_no: str
    versions: List[Union[str, Dict]]
    url: str
    license: str
    abstract: str
    categories: List[str]
    citation_count: Union[int, None]
    pub_date_year_month: int
    introduction: str
    hash: str


class SearchWikiResultImageItem(BaseModel):
    score: float
    url: str
    caption: str
    processed_storage_id: str
    aspect_ratio: float
    exif: dict
    source: List[str]
    distance: float


class SearchResp(BaseModel):
    results: List[SearchWikiResultTextItem]
    images: List[SearchWikiResultImageItem]

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "results": [
                    {
                        "score": 0.5678,
                        "url": "http://example.com",
                        "title": "Example Title",
                        "text": "Example text content related to the query."
                    }
                ],
                "images": [
                    {
                        "score": 0.1234,
                        "url": "http://example.com/image.jpg",
                        "caption": "Example image caption."
                    }
                ]
            }
        }
    )


def _estimate_text_tokens(text: str) -> int:
    """Rough heuristic to approximate token usage from raw text length."""
    if not text:
        return 0
    # Assume roughly four characters per token.
    return max(1, len(text) // 4)


def _raise_quota_exception(exc: UsageLimitExceeded) -> None:
    raise HTTPException(status_code=429, detail=str(exc))


class SearchRespArxiv(BaseModel):
    papers: List[SearchArxivResultTextItem]
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "papers": [
                    {
                        "paper_id": "2209.XXXXX",
                        "submitter": ["Example Submitter"],
                        "authors": ["Example Author 1", "Example Author 2", "Example Author 3"],
                        "title": "Example Title",
                        "comments": "Example comments",
                        "journal_ref": "",
                        "doi": "",
                        "report_no": "",
                        "versions": ["v1", "v2"],
                        "url": "https://arxiv.org/pdf/2209.XXXXX",
                        "license": "http://creativecommons.org/licenses/by/4.0/",
                        "abstract": "Example abstract",
                        "categories": ["Example Category 1", "Example Category 2", "Example Category 3"],
                        "citation_count": None,
                        "introduction": "Example introduction",
                        "hash": "000002a9e37b68f1fd6ed23ddf6d3ad07bd0d60722c094a6391fb2ba8a6fcf03",
                        "title_bm25_score": 0.1234,
                        "abstract_bm25_score": 0.5678,
                        "introduction_bm25_score": 0.9876,
                        "abstract_vector_distance": 0.1234,
                        "abstract_vector_similarity": 0.5678,
                        "introduction_vector_distance": 0.9876,
                        "introduction_vector_similarity": 0.9876,
                        "citation_score": 0.9876,
                        "date_score": 0.9876,
                        "fusion_score": 0.9876,
                        "rank_score": 0.9876,
                    }
                ]
            }
        }
    )


class SearchPubMedResultItem(BaseModel):
    id: str
    pmid: Union[str, None] = None
    pmcid: Union[str, None] = None
    doi: Union[str, None] = None
    hash: Union[str, None] = None
    title: str
    abstract: str
    introduction: str
    categories: List[str]
    pub_date_year: int
    citation_count: Union[int, None]
    journal: Union[str, None] = None
    authors: List[str] = []
    article_id: Union[str, None] = None
    url: Union[str, None] = None
    cite_as_url: Union[str, None] = None
    title_bm25_score: Union[float, None] = None
    abstract_bm25_score: Union[float, None] = None
    introduction_bm25_score: Union[float, None] = None
    abstract_vector_distance: Union[float, None] = None
    abstract_vector_similarity: Union[float, None] = None
    introduction_vector_distance: Union[float, None] = None
    introduction_vector_similarity: Union[float, None] = None
    citation_score: Union[float, None] = None
    date_score: Union[float, None] = None
    fusion_score: Union[float, None] = None
    rank_score: Union[float, None] = None


class SearchRespPubMed(BaseModel):
    articles: List[SearchPubMedResultItem]
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "articles": [
                    {
                        "id": "123456",
                        "pmid": "12345678",
                        "pmcid": "PMC1234567",
                        "doi": "10.1000/example-doi",
                        "hash": "9f9f8c0d2d7a4e7a8f4b9b88a1b2c3d4",
                        "title": "Novel approaches to type 2 diabetes management",
                        "abstract": "Example abstract text...",
                        "introduction": "Example introduction text...",
                        "categories": ["Diabetes", "Metabolism"],
                        "pub_date_year": 2024,
                        "citation_count": 12,
                        "url": "https://pubmed.ncbi.nlm.nih.gov/12345678/",
                        "cite_as_url": "https://pubmed.ncbi.nlm.nih.gov/12345678/",
                        "title_bm25_score": 0.1234,
                        "abstract_bm25_score": 0.5678,
                        "introduction_bm25_score": 0.2345,
                        "abstract_vector_distance": 0.3456,
                        "abstract_vector_similarity": 0.6543,
                        "introduction_vector_distance": 0.4567,
                        "introduction_vector_similarity": 0.5432,
                        "citation_score": 0.321,
                        "date_score": 0.876,
                        "fusion_score": 0.712,
                        "rank_score": 0.701,
                    }
                ]
            }
        }
    )


class GetRespArxiv(BaseModel):
    paper: ArxivMetaItem
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                    "paper": {
                    "id": 123456,
                    "paper_id": "2209.XXXXX",
                    "submitter": ["Example Submitter"],
                    "authors": ["Example Author 1", "Example Author 2", "Example Author 3"],
                    "title": "Example Title",
                    "comments": "Example comments",
                    "journal_ref": "",
                    "doi": "",
                    "report_no": "",
                    "versions": ["v1", "v2"],
                    "url": "https://arxiv.org/pdf/2209.XXXXX",
                    "license": "http://creativecommons.org/licenses/by/4.0/",
                    "abstract": "Example abstract",
                    "categories": ["Example Category 1", "Example Category 2", "Example Category 3"],
                    "citation_count": None,
                    "introduction": "Example introduction",
                    "hash": "000002a9e37b68f1fd6ed23ddf6d3ad07bd0d60722c094a6391fb2ba8a6fcf03",
                }
            }
        }
    )


class KnowledgeCutoffResponse(BaseModel):
    cutoff_date: str
    model_config = ConfigDict(
        json_schema_extra={
            "example": {"cutoff_date": "2024-01"}
        }
    )


class GetMarkdown(BaseModel):
    markdown: str


class GetRespPubMed(BaseModel):
    article: SearchPubMedResultItem
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "article": {
                    "id": "123456",
                    "pmid": "12345678",
                    "pmcid": "PMC1234567",
                    "doi": "10.1000/example-doi",
                    "hash": "9f9f8c0d2d7a4e7a8f4b9b88a1b2c3d4",
                    "title": "Novel approaches to type 2 diabetes management",
                    "abstract": "Example abstract text...",
                    "introduction": "Example introduction text...",
                    "categories": ["Diabetes", "Metabolism"],
                    "pub_date_year_month": 202403,
                    "citation_count": 12,
                    "url": "https://pubmed.ncbi.nlm.nih.gov/12345678/",
                    "cite_as_url": "https://pubmed.ncbi.nlm.nih.gov/12345678/",
                    "title_bm25_score": 0.1234,
                    "abstract_bm25_score": 0.5678,
                    "introduction_bm25_score": 0.2345,
                    "abstract_vector_distance": 0.3456,
                    "abstract_vector_similarity": 0.6543,
                    "introduction_vector_distance": 0.4567,
                    "introduction_vector_similarity": 0.5432,
                    "citation_score": 0.321,
                    "date_score": 0.876,
                    "fusion_score": 0.712,
                    "rank_score": 0.701,
                }
            }
        }
    )


class ErrorResp(BaseModel):
    error: str
    message: str


class UnifiedMetaResponse(BaseModel):
    record: dict[str, Any]


def _string_or_none(value: Any) -> Union[str, None]:
    if value is None:
        return None
    return str(value)


def _normalize_pubmed_article(article: dict) -> dict:
    normalized = dict(article)
    # Ensure identifier fields are strings for schema validation
    normalized['id'] = str(article.get('id', ''))
    normalized['pmid'] = _string_or_none(article.get('pmid'))
    normalized['pmcid'] = _string_or_none(article.get('pmcid'))
    normalized['doi'] = _string_or_none(article.get('doi'))
    normalized['hash'] = _string_or_none(article.get('hash'))
    normalized['url'] = _string_or_none(article.get('url'))
    normalized['cite_as_url'] = _string_or_none(article.get('cite_as_url'))

    categories = article.get('categories') or []
    normalized['categories'] = [str(cat) for cat in categories]

    return normalized


def _resolve_auth_level(payload: dict) -> AuthLevel:
    value = payload.get("auth_level")
    try:
        return AuthLevel(value)
    except (ValueError, TypeError):
        return AuthLevel.AUTHENTICATED


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        handler.init()
    except Exception as e:
        print(f"Failed to initialize services: {str(e)}")
        raise e
    yield
    handler.clean()


app = FastAPI(
    lifespan=lifespan,
    title="Research query service",
    description=(
        "Restful, MCP, and A2A services for querying research corpora. "
        "Supports arXiv and PubMed searches, paper metadata retrieval."
    ),
    version="1.1.0",
    docs_url="/docs",
    redoc_url="/redoc",
    root_path="/api"
)

auth_manager: AuthManager = setup_auth(app)
session_middleware_kwargs = {
    "secret_key": auth_manager.settings.session_secret,
    "same_site": auth_manager.settings.session_cookie_same_site,
    "session_cookie": auth_manager.settings.session_cookie_name,
    "https_only": auth_manager.settings.session_cookie_secure,
}
if auth_manager.settings.session_cookie_max_age_seconds is not None:
    session_middleware_kwargs["max_age"] = auth_manager.settings.session_cookie_max_age_seconds
app.add_middleware(
    GeminiTokenBypassMiddleware,
    allowed_path_prefixes=[
        '/messages',
        '/api/messages',
        '/arxiv/query',
        '/pubmed/query',
        '/api/arxiv/query',
        '/api/pubmed/query',
    ],
    allowed_methods={"POST"},
    env_override="GEMINI_BYPASS_FASTAPI_PATHS",
)
_install_replay_logging(app, "REST")


@app.get("/robots.txt", include_in_schema=False, response_class=PlainTextResponse)
async def robots_txt(request: Request):
    lines = list(_build_robots_lines())
    if not lines:
        lines = ["User-agent: *", "Disallow:"]
    try:
        sitemap_url = apply_base_url(request, str(request.url_for("root_sitemap_index")))
        lines.append(f"Sitemap: {sitemap_url}")
    except Exception:
        pass
    content = "\n".join(lines)
    if not content.endswith("\n"):
        content += "\n"
    return PlainTextResponse(content=content, media_type="text/plain")


def _url_for_dataset_route(request: Request, route_name: str, dataset_key: str, prefix: str) -> str:
    url = request.url_for(route_name, dataset=dataset_key)
    if prefix:
        url = url.include_query_params(prefix=prefix)
    return apply_base_url(request, str(url))


@app.get("/sitemap-index.xml", include_in_schema=False, name="root_sitemap_index")
async def sitemap_index(request: Request):
    locations: list[SitemapLocation] = []
    try:
        locations.append(SitemapLocation(loc=str(request.url_for("static_sitemap"))))
    except Exception:
        pass
    for dataset in DATASETS.values():
        locations.append(
            SitemapLocation(
                loc=_url_for_dataset_route(request, "dataset_sitemap_index", dataset.key, ""),
            )
        )
    xml = build_sitemap_index(locations)
    return Response(content=xml, media_type="application/xml")


@app.get("/sitemaps/static.xml", include_in_schema=False, name="static_sitemap")
async def static_sitemap(request: Request):
    base = get_base_url(request)
    urls = [
        f"{base}/",
        f"{base}/docs",
        f"{base}/redoc",
        f"{base}/openapi.json",
    ]
    unique_urls = list(dict.fromkeys(urls))
    xml = build_urlset(unique_urls)
    return Response(content=xml, media_type="application/xml")


@app.get(
    "/sitemaps/{dataset}/index.xml",
    include_in_schema=False,
    name="dataset_sitemap_index",
)
async def dataset_sitemap_index(dataset: str, request: Request, prefix: str = ""):
    dataset_cfg = get_dataset(dataset)
    normalized_prefix = dataset_cfg.normalize_prefix(prefix)
    values_for_prefix = []
    truncated = False
    if normalized_prefix:
        values_for_prefix, truncated = await dataset_prefix_values(dataset_cfg, normalized_prefix)
    if normalized_prefix and values_for_prefix and not truncated:
        url_entries: list[SitemapUrlEntry] = []
        for item in values_for_prefix:
            for url in dataset_cfg.url_builder(request, item.value):
                url_entries.append(SitemapUrlEntry(loc=url, lastmod=item.lastmod))
        xml = build_urlset(url_entries)
        return Response(content=xml, media_type="application/xml")

    child_chars = await dataset_child_characters(dataset_cfg, normalized_prefix)
    has_exact, exact_lastmod = await dataset_exact_lastmod(dataset_cfg, normalized_prefix)
    if not has_exact and not child_chars:
        raise HTTPException(status_code=404, detail="No sitemap entries for prefix.")

    locations: list[SitemapLocation] = []
    if has_exact:
        locations.append(
            SitemapLocation(
                loc=_url_for_dataset_route(
                    request,
                    "dataset_sitemap_urls",
                    dataset_cfg.key,
                    normalized_prefix,
                ),
                lastmod=exact_lastmod,
            )
        )
    for child in child_chars:
        child_prefix = normalized_prefix + child.char
        locations.append(
            SitemapLocation(
                loc=_url_for_dataset_route(
                    request,
                    "dataset_sitemap_index",
                    dataset_cfg.key,
                    child_prefix,
                ),
                lastmod=child.lastmod,
            )
        )
    xml = build_sitemap_index(locations)
    return Response(content=xml, media_type="application/xml")


@app.get(
    "/sitemaps/{dataset}/urls.xml",
    include_in_schema=False,
    name="dataset_sitemap_urls",
)
async def dataset_sitemap_urls(dataset: str, request: Request, prefix: str):
    dataset_cfg = get_dataset(dataset)
    normalized_prefix = dataset_cfg.normalize_prefix(prefix)
    values = await dataset_values(dataset_cfg, normalized_prefix)
    if not values:
        raise HTTPException(status_code=404, detail="No URLs for prefix.")
    url_entries: list[SitemapUrlEntry] = []
    for item in values:
        for url in dataset_cfg.url_builder(request, item.value):
            url_entries.append(SitemapUrlEntry(loc=url, lastmod=item.lastmod))
    xml = build_urlset(url_entries)
    return Response(content=xml, media_type="application/xml")


# Auth for MCP endpoints only needs API key enforcement.
# mcp_auth_provider = MCPAPIKeyAuthProvider(
#     base_url=os.getenv("API_MCP_BASE_URL"),
#     guard_disabled=auth_manager.settings.guard_disabled,
# )
# pubmed_mcp_auth_provider = MCPAPIKeyAuthProvider(
#     base_url=os.getenv("API_PUBMED_MCP_BASE_URL"),
#     guard_disabled=auth_manager.settings.guard_disabled,
# )
# A separate FastAPI app for MCP so we can control which endpoints
# are exposed as MCP tools (exclude markdown endpoints).
mcp_app = FastAPI(
    title="arXiv MCP tools",
    version="1.0.0",
)


pubmed_mcp_app = FastAPI(
    title="PubMed MCP tools",
    version="1.0.0",
)


# @app.post("/wikipedia/query", response_model=SearchResp, tags=["Search"], operation_id="search_wikipedia")
# async def query_wikipedia(request: TextRequestWiki):
#     """
#     Seek common ground knowledge using a text query from Wikipedia.

#     Args:
#         request (TextRequestWiki): The search request containing text query and pagination parameters

#     Returns:
#         dict: Search results containing articles from Wikipedia

#     Raises:
#         HTTPException: If services are not initialized or search fails
#     """
#     try:
#         # Generate embedding for the input text
#         results, images = await _query_wikipedia(request.query, request.max_results, request.options)
#         return {"results": results, "images": images}

#     except Exception as e:
#         print(f"Search failed: {str(e)}")
#         raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.post(
    "/arxiv/query",
    response_model=SearchRespArxiv,
    tags=["query", "arxiv", "paper", "search", "topic"],
    operation_id="query_arxiv_papers",
)
async def query_arxiv(
    request: TextRequestArxiv,
    auth_user: dict = Depends(
        auth_manager.auth_dependency({"api_key", "gemini_token"})),
):
    """
    Query arXiv papers by topic.

    Args:
        request (TextRequestArxiv): The search request containing topic, max_results and options

    Returns:
        dict: Query results containing papers from arXiv

    Raises:
        HTTPException: If services are not initialized or search fails
    """
    try:
        auth_level = _resolve_auth_level(auth_user)

        user_sub = auth_user.get("sub")
        if auth_level is AuthLevel.AUTHENTICATED:
            if not user_sub:
                raise HTTPException(
                    status_code=401, detail="Missing user identifier")
        else:
            user_sub = None

        papers = await _query_arxiv(request.query, request.max_results, request.options)

        if auth_level is AuthLevel.AUTHENTICATED and user_sub:
            try:
                await record_search_usage(
                    user_sub,
                    request_count=1,
                    token_count=_estimate_text_tokens(request.query),
                )
            except UsageLimitExceeded as exc:
                _raise_quota_exception(exc)

        return {"papers": papers}

    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Search failed: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.post(
    "/pubmed/query",
    response_model=SearchRespPubMed,
    tags=["query", "pubmed", "paper", "search", "topic"],
    operation_id="query_pubmed_articles",
)
async def query_pubmed(
    request: TextRequestPubMed,
    auth_user: dict = Depends(
        auth_manager.auth_dependency({"api_key", "gemini_token"})),
):
    """Query PubMed articles by topic."""

    try:
        auth_level = _resolve_auth_level(auth_user)

        user_sub = auth_user.get("sub")
        if auth_level is AuthLevel.AUTHENTICATED:
            if not user_sub:
                raise HTTPException(
                    status_code=401, detail="Missing user identifier")
        else:
            user_sub = None

        articles = await _query_pubmed(request.query, request.max_results, request.options)
        normalized_articles = [_normalize_pubmed_article(
            article) for article in articles]

        if auth_level is AuthLevel.AUTHENTICATED and user_sub:
            try:
                await record_search_usage(
                    user_sub,
                    request_count=1,
                    token_count=_estimate_text_tokens(request.query),
                )
            except UsageLimitExceeded as exc:
                _raise_quota_exception(exc)

        return {"articles": normalized_articles}

    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"PubMed search failed: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.get("/arxiv/meta/{paper_id}", response_model=GetRespArxiv, tags=["get", "arxiv", "paper", "metadata", "meta", "id"], operation_id="get_arxiv_meta")
async def get_arxiv_meta(paper_id: str):
    """
    Get an arXiv paper metadata by its ID.
    """
    try:
        res = await get_arxiv_meta_by_paper_id_or_hash(paper_id)
        if res is None:
            raise HTTPException(
                status_code=404, detail=f"Paper {paper_id} not found")
        return {"paper": res}
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        if isinstance(e, HTTPException):
            raise e
        else:
            raise HTTPException(
                status_code=500, detail=f"Get failed: {str(e)}")


@app.get(
    "/meta/{identifier}",
    response_model=UnifiedMetaResponse,
    tags=["get", "meta"],
    operation_id="get_unified_meta",
)
async def get_unified_meta(identifier: str):
    identifier = (identifier or '').strip()
    if identifier.lower().startswith('arxiv:'):
        record = await get_arxiv_meta_by_paper_id_or_hash_v2(identifier)
    elif identifier.lower().startswith('pubmed:'):
        record = await get_pubmed_article_by_id_v2(identifier)
    else:
        raise HTTPException(
            status_code=400,
            detail="Identifier must begin with arxiv: or pubmed:",
        )
    if record is None:
        raise HTTPException(status_code=404, detail="Record not found")
    return {"record": record}


@app.get(
    "/arxiv/knowledge_cutoff",
    response_model=KnowledgeCutoffResponse,
    tags=["get", "arxiv", "knowledge", "metadata"],
    operation_id="get_arxiv_knowledge_cutoff",
)
async def get_arxiv_knowledge_cutoff():
    """Get the latest knowledge cutoff date for arXiv content."""
    try:
        cutoff = _get_arxiv_knowledge_cutoff()
        if not cutoff:
            raise HTTPException(
                status_code=404, detail="Knowledge cutoff date not available"
            )
        return {"cutoff_date": cutoff}
    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        raise HTTPException(
            status_code=500, detail=f"Get failed: {str(e)}"
        )


@app.get(
    "/pubmed/knowledge_cutoff",
    response_model=KnowledgeCutoffResponse,
    tags=["get", "pubmed", "knowledge", "metadata"],
    operation_id="get_pubmed_knowledge_cutoff",
)
async def get_pubmed_knowledge_cutoff():
    """Get the latest knowledge cutoff date for PubMed content."""
    try:
        cutoff = _get_pubmed_knowledge_cutoff()
        if not cutoff:
            raise HTTPException(
                status_code=404, detail="Knowledge cutoff date not available"
            )
        return {"cutoff_date": cutoff}
    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        raise HTTPException(
            status_code=500, detail=f"Get failed: {str(e)}"
        )


@app.get(
    "/pubmed/article/{identifier}",
    response_model=GetRespPubMed,
    tags=["get", "pubmed", "article", "metadata", "id"],
    operation_id="get_pubmed_article",
)
async def get_pubmed_article(identifier: str, identifier_type: str = "pmid"):
    """Get a PubMed article by its identifier (pmid, pmcid, doi, uuid, or article_id)."""

    try:
        normalized_type = identifier_type.lower()
        allowed_types = {"article_id", "pmid", "pmcid", "doi", "uuid"}
        if normalized_type not in allowed_types:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported identifier_type '{identifier_type}'. Allowed values: {', '.join(sorted(allowed_types))}",
            )
        res = await _get_pubmed_article_by_id(identifier, normalized_type)
        if res is None:
            raise HTTPException(
                status_code=404, detail=f"Article {identifier} not found")
        return {"article": _normalize_pubmed_article(res)}
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        if isinstance(e, HTTPException):
            raise e
        raise HTTPException(status_code=500, detail=f"Get failed: {str(e)}")


def render_markdown(content: str):
    return PlainTextResponse(content=content, media_type="text/markdown")


@app.get(
    "/arxiv/md/{id_or_hash}",
    tags=["get", "arxiv", "paper", "markdown", "md", "hash"],
    operation_id="get_arxiv_md",
    response_class=PlainTextResponse,
)
async def get_arxiv_md(id_or_hash: str):
    """
    Get an arXiv paper markdown by its ID or hash.

    Returns:
        The markdown content of the paper as plain text with media type text/markdown
    """
    try:
        url, markdown = await get_arxiv_markdown_by_paper_id_or_hash(id_or_hash)
        if url:
            return PlainTextResponse(content=f"Paper URL: {url}", status_code=302, headers={"Location": url})
        if not markdown:
            return PlainTextResponse(content=f"Paper {id_or_hash} not found", status_code=404)
        return render_markdown(markdown)
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        if isinstance(e, HTTPException):
            return PlainTextResponse(content=str(e.detail) if hasattr(e, "detail") else "Error", status_code=e.status_code)
        else:
            return PlainTextResponse(content=f"Get failed: {str(e)}", status_code=500)


@app.get(
    "/arxiv/markdown/{id_or_hash}",
    tags=["get", "arxiv", "paper", "markdown", "md", "hash"],
    operation_id="get_arxiv_markdown",
    response_model=GetMarkdown,
)
async def get_arxiv_markdown(id_or_hash: str):
    """
    Get an arXiv paper markdown by its ID or hash.

    Returns:
        JSON {"markdown": str}
    """
    try:
        markdown = await fetch_arxiv_markdown_by_paper_id_or_hash_for_view(id_or_hash)
        if not markdown:
            raise HTTPException(
                status_code=404, detail=f"Paper {id_or_hash} not found")
        return {"markdown": markdown}
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        if isinstance(e, HTTPException):
            return JSONResponse(
                status_code=e.status_code,
                content={
                    "error": "server_error",
                    "message": str(e.detail) if hasattr(e, "detail") else "Error"
                }
            )
        return JSONResponse(
            status_code=500,
            content={"error": "server_error", "message": str(e)}
        )


async def _load_pubmed_markdown(article_id: str) -> str:
    markdown = await _get_pubmed_markdown_by_article_id(article_id)
    if not markdown:
        raise HTTPException(
            status_code=404, detail=f"Article {article_id} not found")
    return markdown


@app.get(
    "/pubmed/md/{article_id}",
    tags=["get", "pubmed", "article", "markdown", "md", "article_id"],
    operation_id="get_pubmed_md",
    response_class=PlainTextResponse,
)
async def get_pubmed_md(article_id: str):
    try:
        markdown = await _load_pubmed_markdown(article_id)
        return render_markdown(markdown)
    except HTTPException as exc:
        return PlainTextResponse(
            content=str(exc.detail) if hasattr(exc, "detail") else "Error",
            status_code=exc.status_code,
        )
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        return PlainTextResponse(content=f"Get failed: {str(e)}", status_code=500)


@app.get(
    "/pubmed/markdown/{article_id}",
    tags=["get", "pubmed", "article", "markdown", "md", "article_id"],
    operation_id="get_pubmed_markdown",
    response_class=PlainTextResponse,
)
async def get_pubmed_markdown(article_id: str):
    try:
        markdown = await _load_pubmed_markdown(article_id)
        return render_markdown(markdown)
    except HTTPException as exc:
        return PlainTextResponse(
            content=str(exc.detail) if hasattr(exc, "detail") else "Error",
            status_code=exc.status_code,
        )
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        return PlainTextResponse(content=f"Get failed: {str(e)}", status_code=500)


async def get_pubmed_markdown_json(article_id: str):
    try:
        markdown = await _load_pubmed_markdown(article_id)
        return {"markdown": markdown}
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        else:
            print(f"Get failed: {str(e)}")
        if isinstance(e, HTTPException):
            return JSONResponse(
                status_code=e.status_code,
                content={
                    "error": "server_error",
                    "message": str(e.detail) if hasattr(e, "detail") else "Error",
                },
            )
        return JSONResponse(status_code=500, content={"error": "server_error", "message": str(e)})


# Disable image search for now
# @app.post("/image/query", response_model=SearchResp, tags=["Search"], operation_id="search_image")
# async def query_image(
#     image_file: UploadFile = File(...),
#     max_results: int = Form(20)
# ):
#     """
#     Seek common ground knowledge using an image query.

#     Args:
#         image_file (UploadFile): The image file to search with.
#         max_results (int): Maximum number of results to return.

#     Returns:
#         dict: Search results containing similar images

#     Raises:
#         HTTPException: If services are not initialized or search fails
#     """
#     try:
#         results, images = await _query_image(
#             image_file=image_file,
#             max_results=max_results
#         )
#         return {"results": results, "images": images}

#     except Exception as e:
#         print(f"Image search failed: {str(e)}")
#         raise HTTPException(status_code=500, detail=f"Image search failed: {str(e)}")

# Session read endpoints
@app.get("/session/{session_id}", tags=["session"], operation_id="get_session_with_history")
async def get_session_with_history(session_id: str, limit: int = 300):
    try:
        session = _get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")
        history = _get_chat_history(session_id, limit=min(limit, 300))
        return {
            "session": session.to_dict(),
            "history": [h.to_dict() for h in history],
        }
    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            print(traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(e))


mcp_app.add_api_route(
    "/arxiv/query",
    query_arxiv,
    methods=["POST"],
    response_model=SearchRespArxiv,
    tags=["query", "arxiv", "paper", "search", "topic"],
    name="query_arxiv_papers",
)
mcp_app.add_api_route(
    "/arxiv/meta/{paper_id}",
    get_arxiv_meta,
    methods=["GET"],
    response_model=GetRespArxiv,
    tags=["get", "arxiv", "paper", "metadata", "meta", "id"],
    name="get_arxiv_meta",
)
mcp_app.add_api_route(
    "/arxiv/knowledge_cutoff",
    get_arxiv_knowledge_cutoff,
    methods=["GET"],
    response_model=KnowledgeCutoffResponse,
    tags=["get", "arxiv", "knowledge", "metadata"],
    name="get_arxiv_knowledge_cutoff",
)
mcp_app.add_api_route(
    "/arxiv/markdown/{hash}",
    get_arxiv_markdown,
    methods=["GET"],
    response_model=GetMarkdown,
    tags=["get", "arxiv", "paper", "markdown", "md", "hash"],
    name="get_arxiv_markdown",
)

# Generate an MCP server from the separate mcp_app (markdown endpoints hidden from MCP)
mcp_server = FastMCP.from_fastapi(mcp_app)  # , auth=mcp_auth_provider

pubmed_mcp_app.add_api_route(
    "/pubmed/query",
    query_pubmed,
    methods=["POST"],
    response_model=SearchRespPubMed,
    tags=["query", "pubmed", "paper", "search", "topic"],
    name="query_pubmed_articles",
)
pubmed_mcp_app.add_api_route(
    "/pubmed/article/{identifier}",
    get_pubmed_article,
    methods=["GET"],
    response_model=GetRespPubMed,
    tags=["get", "pubmed", "article", "metadata", "id"],
    name="get_pubmed_article",
)
pubmed_mcp_app.add_api_route(
    "/pubmed/knowledge_cutoff",
    get_pubmed_knowledge_cutoff,
    methods=["GET"],
    response_model=KnowledgeCutoffResponse,
    tags=["get", "pubmed", "knowledge", "metadata"],
    name="get_pubmed_knowledge_cutoff",
)
pubmed_mcp_app.add_api_route(
    "/pubmed/markdown/{article_id}",
    get_pubmed_markdown_json,
    methods=["GET"],
    response_model=GetMarkdown,
    tags=["get", "pubmed", "article", "markdown", "md", "article_id"],
    name="get_pubmed_markdown",
)

pubmed_mcp_server = FastMCP.from_fastapi(pubmed_mcp_app)


def run_arxiv_mcp_server(mcp_port: int) -> None:
    _configure_warning_filters()
    print(f"Starting arXiv MCP server on port {mcp_port}...")
    app = mcp_server.http_app()
    mcp_path = getattr(app.state, "path", DEFAULT_RPC_URL) or DEFAULT_RPC_URL
    app.add_middleware(
        GeminiTokenBypassMiddleware,
        allowed_path_prefixes=[mcp_path],
        allowed_methods={"POST"},
        env_override="GEMINI_BYPASS_MCP_PATHS",
    )
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=mcp_port,
        timeout_keep_alive=180,
        timeout_graceful_shutdown=180,
    )


def run_pubmed_mcp_server(pubmed_mcp_port: int) -> None:
    _configure_warning_filters()
    print(f"Starting PubMed MCP server on port {pubmed_mcp_port}...")
    app = pubmed_mcp_server.http_app()
    pubmed_path = getattr(app.state, "path", DEFAULT_RPC_URL) or DEFAULT_RPC_URL
    app.add_middleware(
        GeminiTokenBypassMiddleware,
        allowed_path_prefixes=[pubmed_path],
        allowed_methods={"POST"},
        env_override="GEMINI_BYPASS_PUBMED_MCP_PATHS",
    )
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=pubmed_mcp_port,
        timeout_keep_alive=180,
        timeout_graceful_shutdown=180,
    )


def run_arxiv_a2a_server(a2a_port: int, a2a_card_url: str) -> None:
    _configure_warning_filters()
    print(f"Starting arXiv A2A server on port {a2a_port}...")
    security_schemes, security = build_a2a_security()
    skill = AgentSkill(
        id="arxiv_query_skill",
        name="Arxiv query skill",
        description="""
This skill will help you to query arXiv papers, get arXiv paper metadata, get arXiv paper markdown and any other related questions about arXiv, papers, research, etc.

Any questions about arXiv, papers, research, etc. Please directly pass to this skill.
        """.strip(),
        tags=["arxiv", "papers", "chat"],
        examples=[
            "What is the latest paper on CUDA?"
        ],
        input_modes=["text/plain"],
    )
    public_agent_card = AgentCard(
        name="Arxiv query agent",
        description="""
This agent will help you to query arXiv papers, get arXiv paper metadata, get arXiv paper markdown and any other related questions about arXiv, papers, research, etc.

Any questions about arXiv, papers, research, etc. Please directly pass to this agent.
        """.strip(),
        url=a2a_card_url,
        version="1.0.0",
        default_input_modes=["text/plain", "application/json"],
        default_output_modes=["text/plain", "application/json", "text/markdown"],
        capabilities=AgentCapabilities(streaming=True),
        skills=[skill],
        securitySchemes=security_schemes,
        security=security,
        supports_authenticated_extended_card=False,
    )
    request_handler = DefaultRequestHandler(
        agent_executor=ArxivAgentExecutor(),
        task_store=InMemoryTaskStore(),
    )
    server = A2AStarletteApplication(
        agent_card=public_agent_card,
        http_handler=request_handler,
    )
    app = server.build()
    _install_replay_logging(app, "A2A-ARXIV")
    app.add_middleware(
        A2ABearerAuthMiddleware,
        rpc_path=DEFAULT_RPC_URL,
        guard_disabled=auth_manager.settings.guard_disabled,
        auth_manager=auth_manager,
    )
    app.add_middleware(
        GeminiTokenBypassMiddleware,
        allowed_path_prefixes=[DEFAULT_RPC_URL],
        allowed_methods={"POST"},
        env_override="GEMINI_BYPASS_A2A_PATHS",
    )
    app.add_middleware(SessionMiddleware, **session_middleware_kwargs)
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=a2a_port,
        timeout_keep_alive=180,
        timeout_graceful_shutdown=180,
    )


def run_pubmed_a2a_server(pubmed_a2a_port: int, pubmed_a2a_card_url: str) -> None:
    _configure_warning_filters()
    print(f"Starting PubMed A2A server on port {pubmed_a2a_port}...")
    security_schemes, security = build_a2a_security()
    skill = AgentSkill(
        id="pubmed_query_skill",
        name="PubMed query skill",
        description="""
This skill helps you search PubMed articles, retrieve PubMed metadata, fetch article markdown summaries, and answer research questions related to biomedical literature.

Any PubMed, biomedical, or clinical literature questions should be routed to this skill.
        """.strip(),
        tags=["pubmed", "papers", "biomedical"],
        examples=["Find recent studies discussing GLP-1 agonists"],
        input_modes=["text/plain"],
    )
    public_agent_card = AgentCard(
        name="PubMed query agent",
        description="""
This agent helps you query PubMed, retrieve article metadata, access PubMed article markdown, and summarize biomedical research topics.

Any PubMed or biomedical literature requests should be routed to this agent.
        """.strip(),
        url=pubmed_a2a_card_url,
        version="1.0.0",
        default_input_modes=["text/plain", "application/json"],
        default_output_modes=["text/plain", "application/json", "text/markdown"],
        capabilities=AgentCapabilities(streaming=True),
        skills=[skill],
        securitySchemes=security_schemes,
        security=security,
        supports_authenticated_extended_card=False,
    )
    request_handler = DefaultRequestHandler(
        agent_executor=PubMedAgentExecutor(),
        task_store=InMemoryTaskStore(),
    )
    server = A2AStarletteApplication(
        agent_card=public_agent_card,
        http_handler=request_handler,
    )
    app = server.build()
    _install_replay_logging(app, "A2A-PUBMED")
    app.add_middleware(SessionMiddleware, **session_middleware_kwargs)
    app.add_middleware(
        A2ABearerAuthMiddleware,
        rpc_path=DEFAULT_RPC_URL,
        guard_disabled=auth_manager.settings.guard_disabled,
        auth_manager=auth_manager,
    )
    app.add_middleware(
        GeminiTokenBypassMiddleware,
        allowed_path_prefixes=[DEFAULT_RPC_URL],
        allowed_methods={"POST"},
        env_override="GEMINI_BYPASS_PUBMED_A2A_PATHS",
    )
    app.add_middleware(SessionMiddleware, **session_middleware_kwargs)
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=pubmed_a2a_port,
        timeout_keep_alive=180,
        timeout_graceful_shutdown=180,
    )


def run_uvicorn_server(port: int) -> None:
    _configure_warning_filters()
    print(f"Starting Uvicorn server on port {port}...")
    uvicorn.run(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    # Suppress deprecation warnings
    warnings.filterwarnings("ignore", message=".*fork.*",
                            category=DeprecationWarning)
    warnings.filterwarnings(
        "ignore", message=".*websockets.legacy.*", category=DeprecationWarning)
    warnings.filterwarnings(
        "ignore", message=".*WebSocketServerProtocol.*", category=DeprecationWarning)
    warnings.filterwarnings(
        "ignore", message=".*HTTP_413_REQUEST_ENTITY_TOO_LARGE.*", category=DeprecationWarning)

    port = int(os.getenv("API_SERVER_PORT", 8080))
    mcp_port = int(os.getenv("API_MCP_SERVER_PORT", port + 1))
    a2a_port = int(os.getenv("API_A2A_SERVER_PORT", port + 2))
    a2a_card_url = os.getenv(
        "API_A2A_CARD_URL") or f'http://localhost:{a2a_port}/'

    pubmed_mcp_port = int(os.getenv("API_PUBMED_MCP_SERVER_PORT", port + 3))
    pubmed_a2a_port = int(os.getenv("API_PUBMED_A2A_SERVER_PORT", port + 4))
    pubmed_a2a_card_url = os.getenv(
        "API_PUBMED_A2A_CARD_URL") or f'http://localhost:{pubmed_a2a_port}/'
    # for local testing
    # a2a_card_url = f'http://localhost:{a2a_port}/'

    arxiv_mcp_process = Process(target=run_arxiv_mcp_server, args=(mcp_port,))
    pubmed_mcp_process = Process(target=run_pubmed_mcp_server, args=(pubmed_mcp_port,))
    uvicorn_process = Process(target=run_uvicorn_server, args=(port,))
    arxiv_a2a_process = Process(target=run_arxiv_a2a_server, args=(a2a_port, a2a_card_url))
    pubmed_a2a_process = Process(target=run_pubmed_a2a_server, args=(pubmed_a2a_port, pubmed_a2a_card_url))

    # Function to handle SIGINT (Ctrl+C)
    def handle_sigint(signal_number, frame):
        print("\nShutting down gracefully...")

        # Terminate processes if they exist and are alive
        if arxiv_mcp_process and arxiv_mcp_process.is_alive():
            arxiv_mcp_process.terminate()
        if pubmed_mcp_process and pubmed_mcp_process.is_alive():
            pubmed_mcp_process.terminate()
        if arxiv_a2a_process and arxiv_a2a_process.is_alive():
            arxiv_a2a_process.terminate()
        if pubmed_a2a_process and pubmed_a2a_process.is_alive():
            pubmed_a2a_process.terminate()
        if uvicorn_process and uvicorn_process.is_alive():
            uvicorn_process.terminate()

        # Join processes if they exist
        if arxiv_mcp_process:
            arxiv_mcp_process.join()
        if pubmed_mcp_process:
            pubmed_mcp_process.join()
        if arxiv_a2a_process:
            arxiv_a2a_process.join()
        if pubmed_a2a_process:
            pubmed_a2a_process.join()
        if uvicorn_process:
            uvicorn_process.join()

        print("All processes terminated.")
        exit(0)

    # Register the signal handler
    signal.signal(signal.SIGINT, handle_sigint)

    # Start both processes
    arxiv_mcp_process.start()
    pubmed_mcp_process.start()
    arxiv_a2a_process.start()
    pubmed_a2a_process.start()
    uvicorn_process.start()

    # Wait for both processes to complete
    arxiv_mcp_process.join()
    pubmed_mcp_process.join()
    arxiv_a2a_process.join()
    pubmed_a2a_process.join()
    uvicorn_process.join()
