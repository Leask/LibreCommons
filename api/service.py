# isort: skip_file
# ruff: noqa: I001
# flake8: noqa
# pylint: skip-file
# fmt: off
from lib.env import GlobalConfig, load_root_env
load_root_env()

from api.sitemaps import (
    DATASETS,
    SitemapLocation,
    SitemapUrlEntry,
    apply_base_url,
    build_sitemap_index,
    build_urlset,
    dataset_child_characters,
    dataset_exact_lastmod,
    dataset_prefix_values,
    dataset_values,
    get_base_url,
    get_dataset,
)

from api.agent import (
    ConfigurableA2AStarletteApplication,
    IICAgentExecutor,
)
from lib.tools import (
    get_knowledge_cutoff_date as _get_knowledge_cutoff_dates,
    get_markdown_by_id,
    get_meta_by_id,
    get_preview_by_id,
)

from api.session import (
    get_chat_history_async as _get_chat_history,
    get_session_async as _get_session,
)

from uuid import uuid4
from typing import Any, Dict, List, Optional
from starlette.middleware.sessions import SessionMiddleware
from pydantic import BaseModel, ConfigDict
from multiprocessing import Process
from lib.pubmed import (
    query_pubmed as _query_pubmed,
    QueryConfigurationPubMed,
)
from lib.arxiv import (
    query_arxiv as _query_arxiv,
    QueryConfigurationArxiv,
)
from lib.policy_ca import (
    query_policy_ca as _query_policy_ca,
    QueryConfigurationPolicyCA,
)
from api.lifecycle import clean, init
from fastmcp import FastMCP
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from contextlib import asynccontextmanager
from api.auth.usage import UsageLimitExceeded, record_search_usage
from api.auth.mcp_api_key_provider import MCPAPIKeyAuthProvider
from api.auth.gemini import GeminiTokenBypassMiddleware
from api.auth.a2a_api_key_middleware import A2ABearerAuthMiddleware
from api.auth.service import AuthLevel, AuthManager, setup_auth

import warnings
import logging
import uvicorn
import signal
import os
import json


logger = logging.getLogger(__name__)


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


_configure_warning_filters()

with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message=".*HTTP_413_REQUEST_ENTITY_TOO_LARGE.*",
        category=DeprecationWarning,
    )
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

    logger.info(
        f"\n[REPLAY {channel} {request_id}] Incoming {request.method} {request.url.path}",
    )
    logger.info('%s', curl_command)
    if auth_note:
        logger.info('[REPLAY %s %s] %s', channel, request_id, auth_note)
    if body_truncated:
        logger.info(
            f"[REPLAY {channel} {request_id}] Request body truncated to "
            f"{MAX_REPLAY_BODY_BYTES} bytes for logging.",
        )

    if error is not None:
        logger.error(
            f"[REPLAY {channel} {request_id}] Handler raised {error.__class__.__name__}: {error}",
        )
        return

    logger.info(
        f"[REPLAY {channel} {request_id}] Response status {status_code}",
    )

    if not REPLAY_LOG_RESPONSE_BODY:
        return

    if not response_body:
        logger.info(
            f"[REPLAY {channel} {request_id}] Response body empty.",
        )
        return

    response_text, response_truncated = _decode_body_for_logging(response_body)
    logger.info('%s', response_text)
    if response_truncated:
        logger.info(
            f"[REPLAY {channel} {request_id}] Response body truncated to "
            f"{MAX_REPLAY_BODY_BYTES} bytes for logging.",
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
        "Allow: /api",
        "Allow: /docs",
        "Allow: /redoc",
        "Allow: /documents",
        "Allow: /openapi.json",
        "Allow: /sitemaps",
        "Allow: /sitemap-index.xml",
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


class TextRequestArxiv(BaseModel):
    query: str
    max_results: int = 20
    options: QueryConfigurationArxiv = QueryConfigurationArxiv()
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "query": "I want to know information about CUDA.",
                "max_results": 20,
                "options": {
                    "refine_query": True,
                    "rerank": True,
                    "title_bm25_weight": 0.2,
                    "abstract_bm25_weight": 0.1,
                    "abstract_vector_weight": 0.2,
                    "introduction_bm25_weight": 0.1,
                    "introduction_vector_weight": 0.2,
                    "reference_weight": 0.1,
                    "date_weight": 0.1,
                    "categories": ["cs.AI", "cs.LG"],
                    "organizations": ["NVIDIA", "Google"],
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
    options: QueryConfigurationPubMed = QueryConfigurationPubMed()
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "query": "Latest treatments for type 2 diabetes",
                "max_results": 20,
                "options": {
                    "refine_query": True,
                    "rerank": True,
                    "title_bm25_weight": 0.2,
                    "abstract_bm25_weight": 0.1,
                    "abstract_vector_weight": 0.2,
                    "introduction_bm25_weight": 0.1,
                    "introduction_vector_weight": 0.2,
                    "date_weight": 0.1,
                    "categories": ["Diabetes", "Metabolism"],
                    "journal": ["The Lancet"],
                    "date_range_start": 20190101,
                    "date_range_end": 20241231,
                    "refresh": False,
                },
            }
        }
    )


class TextRequestPolicyCA(BaseModel):
    query: str
    max_results: int = 20
    options: QueryConfigurationPolicyCA = QueryConfigurationPolicyCA()
    model_config = ConfigDict(
        json_schema_extra={
            'example': {
                'query': 'California overtime rule for agricultural workers',
                'max_results': 20,
                'options': {
                    'refine_query': True,
                    'rerank': True,
                    'bm25_weight': 0.8,
                    'vector_weight': 0.2,
                    'hybrid_strategy': 'rrf',
                    'hybrid_rrf_k': 60,
                    'source_slugs': ['ca_dir_iwc_wage_orders'],
                    'instrument_types': ['regulation'],
                    'bindingness': ['binding'],
                    'doc_status': ['effective'],
                    'jurisdiction_codes': ['US-CA'],
                    'date_range_start': None,
                    'date_range_end': None,
                    'refresh': False,
                },
            }
        }
    )


class SearchPaperResultItem(BaseModel):
    id: str
    doi: str
    title: str
    abstract: str
    introduction: str
    authors: List[str]
    organizations: List[str]
    categories: List[str]
    pub_date: Optional[str]
    journal: str
    license: str
    reference_count: int
    url_ii: str
    url_source: str
    url_markdown: str
    extended: Dict[str, Any]


class SearchDocumentsResp(BaseModel):
    documents: List[SearchPaperResultItem]
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "documents": [
                    {
                        "id": "arxiv:2209.00001",
                        "doi": "10.48550/arXiv.2209.XXXXX",
                        "title": "Example Title",
                        "abstract": "Example abstract describing the paper.",
                        "introduction": "Example introduction text...",
                        "authors": [
                            "Example Author 1",
                            "Example Author 2"
                        ],
                        "organizations": ["Example Lab"],
                        "categories": ["cs.AI", "cs.LG"],
                        "pub_date": "2024-05-00",
                        "journal": "Example Journal",
                        "license": "http://creativecommons.org/licenses/by/4.0/",
                        "reference_count": 12,
                        "url_ii": "https://commons.ii.inc/documents/arxiv:2209.00001",
                        "url_source": "https://arxiv.org/abs/2209.00001",
                        "url_markdown": (
                            "https://example/api/markdown/plain/"
                            "arxiv:2209.00001"
                        ),
                        "extended": {
                            "id": "2209.00001",
                            "submitter": "Example Submitter",
                            "report_no": "",
                            "versions": ["v1", "v2"],
                            "url_pdf": "https://arxiv.org/pdf/2209.XXXXX",
                            "comments": "Example comments",
                            "title_bm25_score": 0.42,
                            "abstract_bm25_score": 0.55,
                            "introduction_bm25_score": 0.37,
                            "abstract_vector_distance": 0.12,
                            "abstract_vector_similarity": 0.88,
                            "introduction_vector_distance": 0.33,
                            "introduction_vector_similarity": 0.67,
                            "citation_score": 0.64,
                            "date_score": 0.91,
                            "fusion_score": 0.82,
                            "rank_score": 0.8
                        }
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


class KnowledgeCutoffResponse(BaseModel):
    arxiv_cutoff_date: str
    pubmed_cutoff_date: str
    policy_ca_cutoff_date: Optional[str]
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "arxiv_cutoff_date": "2024-01",
                "pubmed_cutoff_date": "2024-03-15",
                "policy_ca_cutoff_date": "2026-01-01",
            }
        }
    )


class GetMarkdown(BaseModel):
    markdown: str


class ErrorResp(BaseModel):
    error: str
    message: str


class MetaResponse(BaseModel):
    paper: dict[str, Any]


def _resolve_auth_level(payload: dict) -> AuthLevel:
    value = payload.get("auth_level")
    try:
        return AuthLevel(value)
    except (ValueError, TypeError):
        return AuthLevel.AUTHENTICATED


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        await init()
    except Exception as e:
        logger.exception('Failed to initialize services: %s', e)
        raise e
    yield
    await clean()


def render_markdown(content: str):
    return PlainTextResponse(content=content, media_type="text/markdown")


app = FastAPI(
    lifespan=lifespan,
    title="Research query service",
    description=(
        "Restful, MCP, and A2A services for querying research corpora. "
        "Supports arXiv, PubMed, and policy queries plus metadata retrieval."
    ),
    version="1.1.0",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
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
        '/query',
        '/api/messages',
        '/api/query',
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
        sitemap_url = apply_base_url(request, str(
            request.url_for("root_sitemap_index")))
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
        locations.append(SitemapLocation(
            loc=str(request.url_for("static_sitemap"))))
    except Exception:
        pass
    for dataset in DATASETS.values():
        locations.append(
            SitemapLocation(
                loc=_url_for_dataset_route(
                    request, "dataset_sitemap_index", dataset.key, ""),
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
            for url in dataset_cfg.url_builder(request, dataset_cfg.key, item.value):
                url_entries.append(SitemapUrlEntry(
                    loc=url, lastmod=item.lastmod))
        xml = build_urlset(url_entries)
        return Response(content=xml, media_type="application/xml")

    child_chars = await dataset_child_characters(dataset_cfg, normalized_prefix)
    has_exact, exact_lastmod = await dataset_exact_lastmod(dataset_cfg, normalized_prefix)
    if not has_exact and not child_chars:
        raise HTTPException(
            status_code=404, detail="No sitemap entries for prefix.")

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
        for url in dataset_cfg.url_builder(request, dataset_cfg.key, item.value):
            url_entries.append(SitemapUrlEntry(loc=url, lastmod=item.lastmod))
    xml = build_urlset(url_entries)
    return Response(content=xml, media_type="application/xml")


@app.get(
    "/api/preview/{document_id:path}",
    include_in_schema=True,
    tags=["preview", "document"],
)
async def preview_document(document_id: str, refresh: bool = False):
    """
    Get a preview image for a document.
    Redirects to the generated image URL.
    """
    url = await get_preview_by_id(document_id, refresh=refresh)
    return RedirectResponse(url)


@app.post(
    "/api/query/arxiv",
    response_model=SearchDocumentsResp,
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
        request: The search request containing topic, max_results and options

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
        papers = await _query_arxiv(
            request.query,
            request.max_results,
            request.options,
        )
        if auth_level is AuthLevel.AUTHENTICATED and user_sub:
            try:
                await record_search_usage(
                    user_sub,
                    request_count=1,
                    token_count=_estimate_text_tokens(request.query),
                )
            except UsageLimitExceeded as exc:
                _raise_quota_exception(exc)
        return {"documents": papers}
    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            logger.exception('Search failed: %s', e)
        else:
            logger.error('Search failed: %s', e)
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.post(
    "/api/query/pubmed",
    response_model=SearchDocumentsResp,
    tags=["query", "pubmed", "paper", "search", "topic"],
    operation_id="query_pubmed_articles",
)
async def query_pubmed(
    request: TextRequestPubMed,
    auth_user: dict = Depends(
        auth_manager.auth_dependency({"api_key", "gemini_token"})),
):
    """
    Query PubMed articles by topic.

    Args:
        request: The search request containing topic, max_results and options

    Returns:
        dict: Query results containing articles from PubMed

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

        articles = await _query_pubmed(request.query, request.max_results, request.options)

        if auth_level is AuthLevel.AUTHENTICATED and user_sub:
            try:
                await record_search_usage(
                    user_sub,
                    request_count=1,
                    token_count=_estimate_text_tokens(request.query),
                )
            except UsageLimitExceeded as exc:
                _raise_quota_exception(exc)

        return {"documents": articles}

    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            logger.exception('PubMed search failed: %s', e)
        else:
            logger.error('PubMed search failed: %s', e)
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.post(
    "/api/query/policy-ca",
    response_model=SearchDocumentsResp,
    tags=["query", "policy", "legal", "search", "topic"],
    operation_id="query_policy_ca_documents",
)
async def query_policy_ca(
    request: TextRequestPolicyCA,
    auth_user: dict = Depends(
        auth_manager.auth_dependency({"api_key", "gemini_token"})),
):
    """
    Query policy_ca documents by topic.

    Args:
        request: The search request containing topic, max_results and options

    Returns:
        dict: Query results containing policy documents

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

        documents = await _query_policy_ca(
            request.query,
            request.max_results,
            request.options,
        )

        if auth_level is AuthLevel.AUTHENTICATED and user_sub:
            try:
                await record_search_usage(
                    user_sub,
                    request_count=1,
                    token_count=_estimate_text_tokens(request.query),
                )
            except UsageLimitExceeded as exc:
                _raise_quota_exception(exc)

        return {"documents": documents}

    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            logger.exception('policy_ca search failed: %s', e)
        else:
            logger.error('policy_ca search failed: %s', e)
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.get(
    "/api/meta/{identifier:path}",
    response_model=MetaResponse,
    tags=["get", "meta"],
    operation_id="get_unified_meta",
)
async def get_unified_meta(identifier: str):
    try:
        record = await get_meta_by_id(identifier)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"paper": record}


@app.get(
    "/api/knowledge/cutoff",
    response_model=KnowledgeCutoffResponse,
    tags=["get", "knowledge", "metadata"],
    operation_id="get_knowledge_cutoff",
)
async def get_knowledge_cutoff():
    """Get the latest knowledge cutoff dates for all supported corpora."""
    try:
        cutoffs = await _get_knowledge_cutoff_dates()
        arxiv_cutoff = cutoffs.get("arxiv_cutoff_date")
        pubmed_cutoff = cutoffs.get("pubmed_cutoff_date")
        policy_ca_cutoff = cutoffs.get("policy_ca_cutoff_date")
        missing = []
        if not arxiv_cutoff:
            missing.append("arXiv")
        if not pubmed_cutoff:
            missing.append("PubMed")
        if missing:
            missing_str = ", ".join(missing)
            raise HTTPException(
                status_code=404,
                detail=f"Knowledge cutoff date not available for {missing_str}",
            )
        return {
            "arxiv_cutoff_date": arxiv_cutoff,
            "pubmed_cutoff_date": pubmed_cutoff,
            "policy_ca_cutoff_date": policy_ca_cutoff,
        }
    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            logger.exception('Get failed: %s', e)
        else:
            logger.error('Get failed: %s', e)
        raise HTTPException(
            status_code=500, detail=f"Get failed: {str(e)}"
        )


@app.get(
    "/api/markdown/plain/{identifier:path}",
    tags=["get", "markdown", "arxiv", "pubmed", "policy", "plain-text"],
    operation_id="get_markdown_plain",
    response_class=PlainTextResponse,
)
async def get_md_plain(identifier: str):
    """
    Get an article's markdown as plain text by its unified identifier.
    Format examples: 'arxiv:2501.01234', 'arxiv:doi:10.xxxx/yyyy',
    'pubmed:PMC10554290', 'pubmed:PMID12345678',
    'policy:us-ca:<document_id>'.
    Returns the markdown content, a redirect, or an error.
    """
    try:
        url, markdown = await get_markdown_by_id(identifier, force_fetch=False)
        if url:
            return PlainTextResponse(content=f"Content URL: {url}", status_code=302, headers={"Location": url})
        if markdown:
            return render_markdown(markdown)
        raise HTTPException(
            status_code=404, detail=f"Content not found for identifier: {identifier}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            logger.exception('Failed to get markdown: %s', e)
        raise HTTPException(
            status_code=500, detail=f"Failed to get markdown: {str(e)}")


@app.get(
    "/api/markdown/json/{identifier:path}",
    tags=["get", "markdown", "arxiv", "pubmed", "policy", "json"],
    operation_id="get_markdown_json",
    response_model=GetMarkdown,
)
async def get_md_json(identifier: str):
    """
    Get an article's markdown as JSON by its unified identifier.
    Format examples: 'arxiv:2501.01234', 'arxiv:doi:10.xxxx/yyyy',
    'pubmed:PMC10554290', 'pubmed:PMID12345678',
    'policy:us-ca:<document_id>'.
    Returns a JSON object with the markdown content.
    """
    try:
        _, markdown = await get_markdown_by_id(identifier, force_fetch=True)
        if markdown is None:
            raise HTTPException(
                status_code=404, detail=f"Content not found for identifier: {identifier}")
        return {"markdown": markdown}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            logger.exception('Failed to get markdown JSON: %s', e)
        raise HTTPException(
            status_code=500, detail=f"Failed to get markdown: {str(e)}")


# Session read endpoints
@app.get("/api/session/{session_id}", tags=["session"], operation_id="get_session_with_history")
async def get_session_with_history(session_id: str, limit: int = 300):
    try:
        session = await _get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")
        history = await _get_chat_history(session_id, limit=min(limit, 300))
        return {
            "session": session.to_dict(),
            "history": [h.to_dict() for h in history],
        }
    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            logger.exception('Failed to get session with history: %s', e)
        raise HTTPException(status_code=500, detail=str(e))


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
    title="II-Commons MCP tools",
    version="1.0.0",
)
mcp_app.add_api_route(
    "/query/arxiv",
    query_arxiv,
    methods=["POST"],
    response_model=SearchDocumentsResp,
    tags=["query", "arxiv", "paper", "search", "topic"],
    name="query_arxiv_papers",
)
mcp_app.add_api_route(
    "/query/pubmed",
    query_pubmed,
    methods=["POST"],
    response_model=SearchDocumentsResp,
    tags=["query", "pubmed", "article", "search", "topic"],
    name="query_pubmed_articles",
)
mcp_app.add_api_route(
    "/query/policy-ca",
    query_policy_ca,
    methods=["POST"],
    response_model=SearchDocumentsResp,
    tags=["query", "policy", "legal", "search", "topic"],
    name="query_policy_ca_documents",
)
mcp_app.add_api_route(
    "/knowledge/cutoff",
    get_knowledge_cutoff,
    methods=["GET"],
    response_model=KnowledgeCutoffResponse,
    tags=["get", "knowledge", "metadata", "cutoff"],
    name="get_knowledge_cutoff",
)
mcp_app.add_api_route(
    "/markdown/json/{identifier:path}",
    get_md_json,
    methods=["GET"],
    response_model=GetMarkdown,
    tags=["get", "arxiv", "pubmed", "policy", "markdown", "json"],
    name="get_document_markdown",
)
# Generate an MCP server from the separate mcp_app (markdown endpoints hidden from MCP)
mcp_server = FastMCP.from_fastapi(mcp_app)  # , auth=mcp_auth_provider


def run_arxiv_mcp_server(mcp_port: int) -> None:
    _configure_warning_filters()
    logger.info('Starting MCP server on port %s...', mcp_port)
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


def run_iic_a2a_server(a2a_port: int, a2a_card_url: str) -> None:
    _configure_warning_filters()
    logger.info('Starting A2A server on port %s...', a2a_port)
    security_schemes, security = build_a2a_security()
    document_query_skill = AgentSkill(
        id="document_query_skill",
        name="arXiv / PubMed / policy query skill",
        description=(
            "Query arXiv papers, PubMed articles, and policy documents; "
            "get document metadata and markdown content."
        ),
        tags=["arxiv", "paper", "scientific",
              "pubmed", "article", "biomedical", "policy", "legal"],
        examples=["What is the latest paper on CUDA?"],
        input_modes=["text/plain"],
    )
    public_agent_card = AgentCard(
        name="II-commons arXiv / PubMed / policy agent",
        description=(
            "This agent can query arXiv papers, PubMed articles, and "
            "policy documents and answer related questions."
        ),
        url=a2a_card_url,
        version="1.0.0",
        default_input_modes=["text/plain", "application/json"],
        default_output_modes=["text/plain",
                              "application/json", "text/markdown"],
        capabilities=AgentCapabilities(streaming=True),
        skills=[document_query_skill],
        securitySchemes=security_schemes,
        security=security,
        supports_authenticated_extended_card=False,
    )
    request_handler = DefaultRequestHandler(
        agent_executor=IICAgentExecutor(),
        task_store=InMemoryTaskStore(),
    )
    server = ConfigurableA2AStarletteApplication(
        agent_card=public_agent_card,
        http_handler=request_handler,
    )
    ping_interval = server.sse_ping_interval_seconds
    logger.info('A2A SSE ping interval: %ss', ping_interval)
    app = server.build()
    _install_replay_logging(app, "IIC-A2A")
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


def run_uvicorn_server(port: int) -> None:
    _configure_warning_filters()
    logger.info('Starting API server on port %s...', port)
    uvicorn.run(app, host="0.0.0.0", port=port)


def main() -> int:
    # Suppress deprecation warnings
    logging.basicConfig(
        level=GlobalConfig.LOG_LEVEL,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    )
    warnings.filterwarnings('ignore', message='.*fork.*',
                            category=DeprecationWarning)
    warnings.filterwarnings(
        'ignore', message='.*websockets.legacy.*', category=DeprecationWarning)
    warnings.filterwarnings(
        'ignore', message='.*WebSocketServerProtocol.*',
        category=DeprecationWarning,
    )
    warnings.filterwarnings(
        'ignore',
        message='.*HTTP_413_REQUEST_ENTITY_TOO_LARGE.*',
        category=DeprecationWarning,
    )

    port = int(os.getenv('API_SERVER_PORT', 8080))
    mcp_port = int(os.getenv('API_MCP_SERVER_PORT', port + 1))
    a2a_port = int(os.getenv('API_A2A_SERVER_PORT', port + 2))
    a2a_card_url = os.getenv(
        'API_A2A_CARD_URL') or f'http://localhost:{a2a_port}/'

    mcp_process = Process(target=run_arxiv_mcp_server, args=(mcp_port,))
    uvicorn_process = Process(target=run_uvicorn_server, args=(port,))
    a2a_process = Process(
        target=run_iic_a2a_server, args=(a2a_port, a2a_card_url))

    # Function to handle SIGINT (Ctrl+C)
    def handle_sigint(signal_number, frame):
        logger.info('Shutting down gracefully...')
        # Terminate processes if they exist and are alive
        if mcp_process and mcp_process.is_alive():
            mcp_process.terminate()
        if a2a_process and a2a_process.is_alive():
            a2a_process.terminate()
        if uvicorn_process and uvicorn_process.is_alive():
            uvicorn_process.terminate()
        # Join processes if they exist
        if mcp_process:
            mcp_process.join()
        if a2a_process:
            a2a_process.join()
        if uvicorn_process:
            uvicorn_process.join()
        logger.info('All processes terminated.')
        exit(0)

    # Register the signal handler
    signal.signal(signal.SIGINT, handle_sigint)

    # Start both processes
    mcp_process.start()
    a2a_process.start()
    uvicorn_process.start()
    # Wait for both processes to complete
    mcp_process.join()
    a2a_process.join()
    uvicorn_process.join()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
