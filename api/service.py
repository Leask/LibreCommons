# isort: skip_file
# ruff: noqa: I001
# flake8: noqa
# pylint: skip-file
# fmt: off
from lib.env import GlobalConfig, build_api_public_url, load_root_env
load_root_env()

from api.sitemaps import (
    DATASETS,
    SitemapLocation,
    SitemapUrlEntry,
    apply_base_url,
    build_sitemap_index,
    build_urlset,
    dataset_day_entries,
    dataset_day_page_count,
    dataset_month_entries,
    dataset_page_values,
    dataset_year_entries,
    format_bucket,
    get_base_url,
    get_dataset,
    page_count_to_total_pages,
)

from api.agent import (
    A2AHttpApplication,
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
from pydantic import BaseModel, ConfigDict, Field
from lib.pubmed import (
    query_pubmed as _query_pubmed,
    QueryConfigurationPubMed,
)
from lib.arxiv import (
    query_arxiv as _query_arxiv,
    QueryConfigurationArxiv,
)
from lib.policy import (
    QueryConfigurationPolicy,
    query_policy as _query_policy_documents,
)
from lib import github_repo
from api.lifecycle import clean, init
from fastmcp import FastMCP
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from contextlib import AsyncExitStack, asynccontextmanager
from api.auth.usage import UsageLimitExceeded, record_search_usage
from api.auth.llm import LLMTokenBypassMiddleware
from api.auth.a2a_api_key_middleware import A2ABearerAuthMiddleware
from api.auth.service import AuthLevel, AuthManager, setup_auth

import warnings
import logging
import uvicorn
import os
import json


logger = logging.getLogger(__name__)
MCP_MOUNT_PATH = '/api/mcp'
A2A_MOUNT_PATH = '/api/a2a'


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
        AgentInterface,
        AgentSkill,
    )
    from a2a.utils.constants import DEFAULT_RPC_URL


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


def _default_arxiv_options() -> QueryConfigurationArxiv:
    return QueryConfigurationArxiv(refine_query=True, rerank=True)


def _default_pubmed_options() -> QueryConfigurationPubMed:
    return QueryConfigurationPubMed(refine_query=True, rerank=True)


def _default_policy_options() -> QueryConfigurationPolicy:
    return QueryConfigurationPolicy(refine_query=True, rerank=True)


def _default_github_options() -> github_repo.QueryConfigurationGitHub:
    return github_repo.QueryConfigurationGitHub(refine_query=True, rerank=True)


class TextRequestArxiv(BaseModel):
    topic: str
    max_results: int = 20
    options: QueryConfigurationArxiv = Field(
        default_factory=_default_arxiv_options
    )
    model_config = ConfigDict(
        extra='forbid',
        json_schema_extra={
            "example": {
                "topic": "I want to know information about CUDA.",
                "max_results": 20,
                "options": {
                    "refine_query": True,
                    "rerank": True,
                    "categories": ["cs.AI", "cs.LG"],
                    "organizations": ["NVIDIA", "Google"],
                    "date_range_start": 198905,
                    "date_range_end": 198907
                },
            }
        }
    )


class TextRequestPubMed(BaseModel):
    topic: str
    max_results: int = 20
    options: QueryConfigurationPubMed = Field(
        default_factory=_default_pubmed_options
    )
    model_config = ConfigDict(
        extra='forbid',
        json_schema_extra={
            "example": {
                "topic": "Latest treatments for type 2 diabetes",
                "max_results": 20,
                "options": {
                    "refine_query": True,
                    "rerank": True,
                    "categories": ["Diabetes", "Metabolism"],
                    "journal": ["The Lancet"],
                    "date_range_start": 20190101,
                    "date_range_end": 20241231,
                },
            }
        }
    )


class TextRequestPolicy(BaseModel):
    topic: str
    max_results: int = 20
    options: QueryConfigurationPolicy = Field(
        default_factory=_default_policy_options
    )
    model_config = ConfigDict(
        extra='forbid',
        json_schema_extra={
            'example': {
                'topic': 'state overtime rule for agricultural workers',
                'max_results': 20,
                'options': {
                    'refine_query': True,
                    'rerank': True,
                    'jurisdictions': ['US-CA'],
                    'snippet_chars': 280,
                },
            }
        }
    )


class TextRequestGitHub(BaseModel):
    topic: str
    max_results: int = 20
    options: github_repo.QueryConfigurationGitHub = Field(
        default_factory=_default_github_options
    )
    model_config = ConfigDict(
        extra='forbid',
        json_schema_extra={
            'example': {
                'topic': 'CUDA setup guide',
                'max_results': 20,
                'options': {
                    'refine_query': True,
                    'rerank': True,
                    'repos': ['intelligent-internet/ii-commons-dev'],
                    'branch': 'main',
                    'snippet_chars': 280,
                    'chunks_per_document': 3,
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
    publish_date: Optional[str]
    journal: str
    license: str
    url: str
    url_source: str
    url_markdown: str
    extended: Dict[str, Any]
    model_config = ConfigDict(extra='allow')


class SearchDocumentsResp(BaseModel):
    documents: List[SearchPaperResultItem]
    message: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "documents": [
                    {
                        "id": "arXiv:2209.00001",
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
                        "publish_date": "2024-05-00",
                        "journal": "Example Journal",
                        "license": "http://creativecommons.org/licenses/by/4.0/",
                        "url": "https://commons.ii.inc/documents/arXiv:2209.00001",
                        "url_source": "https://arxiv.org/abs/2209.00001",
                        "url_markdown": (
                            "https://example/api/markdown/plain/"
                            "arXiv:2209.00001"
                        ),
                        "extended": {
                            "submitter": "Example Submitter",
                            "citation_count": 12,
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
    policy_tx_cutoff_date: Optional[str] = None
    policy_wa_cutoff_date: Optional[str] = None
    timezone: str = '+00:00'
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "arxiv_cutoff_date": "2024-01-02",
                "pubmed_cutoff_date": "2024-03-15",
                "policy_ca_cutoff_date": "2026-01-01",
                "policy_tx_cutoff_date": "2026-01-01",
                "policy_wa_cutoff_date": "2026-01-01",
                "timezone": "+00:00",
            }
        }
    )


class GetMarkdown(BaseModel):
    markdown: str


class MetaResponse(BaseModel):
    paper: dict[str, Any]


class GitHubRepoSourceRequest(BaseModel):
    repo: str
    branch: str = 'main'
    include_globs: list[str] = Field(default_factory=list)
    exclude_globs: list[str] = Field(default_factory=list)
    enabled: bool = True
    model_config = ConfigDict(extra='forbid')


class GitHubRepoBatchUpsertRequest(BaseModel):
    repos: List[GitHubRepoSourceRequest]
    model_config = ConfigDict(extra='forbid')


class GitHubRepoDeleteRequestItem(BaseModel):
    repo: str
    branch: str = 'main'
    model_config = ConfigDict(extra='forbid')


class GitHubRepoBatchDeleteRequest(BaseModel):
    repos: List[GitHubRepoDeleteRequestItem]
    model_config = ConfigDict(extra='forbid')


class GitHubRepoSourceResponseItem(BaseModel):
    id: str
    owner: str
    repo: str
    branch: str
    enabled: bool
    include_globs: List[str] = Field(default_factory=list)
    exclude_globs: List[str] = Field(default_factory=list)
    last_seen_head_sha: Optional[str] = None
    last_synced_head_sha: Optional[str] = None
    last_checked_at: Optional[str] = None
    last_synced_at: Optional[str] = None
    last_error_at: Optional[str] = None
    last_error_message: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    doc_count: int = 0
    active_doc_count: int = 0
    model_config = ConfigDict(extra='allow')


class GitHubRepoBatchResponse(BaseModel):
    repos: List[GitHubRepoSourceResponseItem]


class GitHubRepoDeleteResponseItem(BaseModel):
    id: str
    owner: str
    repo: str
    branch: str
    model_config = ConfigDict(extra='allow')


class GitHubRepoDeleteResponse(BaseModel):
    deleted: List[GitHubRepoDeleteResponseItem]


def _resolve_auth_level(payload: dict) -> AuthLevel:
    value = payload.get("auth_level")
    try:
        return AuthLevel(value)
    except (ValueError, TypeError):
        return AuthLevel.AUTHENTICATED


def _normalize_path_prefix(path: str) -> str:
    normalized = (path or '/').rstrip('/')
    return normalized or '/'


def _join_path_prefix(base_path: str, child_path: str) -> str:
    base = _normalize_path_prefix(base_path)
    child = _normalize_path_prefix(child_path)
    if base == '/':
        return child
    if child == '/':
        return base
    return f'{base}{child}'


def _serialize_github_repo_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    serialized: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        for key in (
            'last_checked_at',
            'last_synced_at',
            'last_error_at',
            'created_at',
            'updated_at',
        ):
            value = item.get(key)
            if hasattr(value, 'isoformat'):
                item[key] = value.isoformat()
        serialized.append(item)
    return serialized


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        await init()
    except Exception as e:
        logger.exception('Failed to initialize services: %s', e)
        raise e
    try:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(mcp_http_app.router.lifespan_context(mcp_http_app))
            await stack.enter_async_context(a2a_http_app.router.lifespan_context(a2a_http_app))
            yield
    finally:
        await clean()


def render_markdown(content: str):
    return PlainTextResponse(content=content, media_type="text/markdown")


app = FastAPI(
    lifespan=lifespan,
    title="Research query service",
    description=(
        "Restful, MCP, and A2A services for querying research corpora. "
        "Supports arXiv, PubMed, policy, and GitHub repo document queries "
        "plus metadata retrieval."
    ),
    version="1.1.0",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

auth_manager: AuthManager = setup_auth(app)
QUERY_AUTH_METHODS = {'api_key', 'llm_api_key', 'anonymous', 'disabled'}
MANAGEMENT_AUTH_METHODS = {'api_key', 'session', 'disabled'}
session_middleware_kwargs = {
    "secret_key": auth_manager.settings.session_secret,
    "same_site": auth_manager.settings.session_cookie_same_site,
    "session_cookie": auth_manager.settings.session_cookie_name,
    "https_only": auth_manager.settings.session_cookie_secure,
}
if auth_manager.settings.session_cookie_max_age_seconds is not None:
    session_middleware_kwargs["max_age"] = auth_manager.settings.session_cookie_max_age_seconds

app.add_middleware(
    LLMTokenBypassMiddleware,
    allowed_path_prefixes=[
        '/messages',
        '/query',
        '/api/messages',
        '/api/query',
    ],
    allowed_methods={"POST"},
    env_override='LLM_BYPASS_FASTAPI_PATHS',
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
    del prefix
    url = request.url_for(route_name, dataset=dataset_key)
    return apply_base_url(request, str(url))


def _url_for_year_route(
    request: Request,
    dataset_key: str,
    year: int,
) -> str:
    return apply_base_url(
        request,
        str(
            request.url_for(
                'dataset_sitemap_year_index',
                dataset=dataset_key,
                year=year,
            )
        ),
    )


def _url_for_month_route(
    request: Request,
    dataset_key: str,
    year: int,
    month: int,
) -> str:
    return apply_base_url(
        request,
        str(
            request.url_for(
                'dataset_sitemap_month_index',
                dataset=dataset_key,
                year=year,
                month=format_bucket(month),
            )
        ),
    )


def _url_for_day_route(
    request: Request,
    dataset_key: str,
    year: int,
    month: int,
    day: int,
) -> str:
    return apply_base_url(
        request,
        str(
            request.url_for(
                'dataset_sitemap_day_index',
                dataset=dataset_key,
                year=year,
                month=format_bucket(month),
                day=format_bucket(day),
            )
        ),
    )


def _url_for_page_route(
    request: Request,
    dataset_key: str,
    year: int,
    month: int,
    day: int,
    page: int,
) -> str:
    return apply_base_url(
        request,
        str(
            request.url_for(
                'dataset_sitemap_page',
                dataset=dataset_key,
                year=year,
                month=format_bucket(month),
                day=format_bucket(day),
                page=page,
            )
        ),
    )


@app.get("/sitemap-index.xml", include_in_schema=False, name="root_sitemap_index")
async def sitemap_index(request: Request):
    locations: list[SitemapLocation] = []
    try:
        locations.append(SitemapLocation(
            loc=apply_base_url(request, str(request.url_for("static_sitemap"))),
        ))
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
async def dataset_sitemap_index(dataset: str, request: Request):
    dataset_cfg = get_dataset(dataset)
    years = await dataset_year_entries(dataset_cfg)
    locations: list[SitemapLocation] = []
    for item in years:
        locations.append(
            SitemapLocation(
                loc=_url_for_year_route(request, dataset_cfg.key, item.value),
            )
        )
    xml = build_sitemap_index(locations)
    return Response(content=xml, media_type="application/xml")


@app.get(
    "/sitemaps/{dataset}/{year}/index.xml",
    include_in_schema=False,
    name="dataset_sitemap_year_index",
)
async def dataset_sitemap_year_index(
    dataset: str,
    year: int,
    request: Request,
):
    dataset_cfg = get_dataset(dataset)
    months = await dataset_month_entries(dataset_cfg, year)
    locations: list[SitemapLocation] = []
    for item in months:
        locations.append(
            SitemapLocation(
                loc=_url_for_month_route(
                    request,
                    dataset_cfg.key,
                    year,
                    item.value,
                ),
            )
        )
    xml = build_sitemap_index(locations)
    return Response(content=xml, media_type="application/xml")


@app.get(
    "/sitemaps/{dataset}/{year}/{month}/index.xml",
    include_in_schema=False,
    name="dataset_sitemap_month_index",
)
async def dataset_sitemap_month_index(
    dataset: str,
    year: int,
    month: int,
    request: Request,
):
    dataset_cfg = get_dataset(dataset)
    days = await dataset_day_entries(dataset_cfg, year, month)
    locations: list[SitemapLocation] = []
    for item in days:
        locations.append(
            SitemapLocation(
                loc=_url_for_day_route(
                    request,
                    dataset_cfg.key,
                    year,
                    month,
                    item.value,
                ),
            )
        )
    xml = build_sitemap_index(locations)
    return Response(content=xml, media_type="application/xml")


@app.get(
    "/sitemaps/{dataset}/{year}/{month}/{day}/index.xml",
    include_in_schema=False,
    name="dataset_sitemap_day_index",
)
async def dataset_sitemap_day_index(
    dataset: str,
    year: int,
    month: int,
    day: int,
    request: Request,
):
    dataset_cfg = get_dataset(dataset)
    doc_count = await dataset_day_page_count(
        dataset_cfg,
        year,
        month,
        day,
    )
    total_pages = page_count_to_total_pages(doc_count)
    locations: list[SitemapLocation] = []
    for page in range(1, total_pages + 1):
        locations.append(
            SitemapLocation(
                loc=_url_for_page_route(
                    request,
                    dataset_cfg.key,
                    year,
                    month,
                    day,
                    page,
                ),
            )
        )
    xml = build_sitemap_index(locations)
    return Response(content=xml, media_type="application/xml")


@app.get(
    "/sitemaps/{dataset}/{year}/{month}/{day}/{page}.xml",
    include_in_schema=False,
    name="dataset_sitemap_page",
)
async def dataset_sitemap_page(
    dataset: str,
    year: int,
    month: int,
    day: int,
    page: int,
    request: Request,
):
    dataset_cfg = get_dataset(dataset)
    values = await dataset_page_values(
        dataset_cfg,
        year,
        month,
        day,
        page,
    )
    if not values:
        raise HTTPException(status_code=404, detail='No URLs for page.')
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
    auth_user: dict = Depends(auth_manager.auth_dependency(QUERY_AUTH_METHODS)),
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
            request.topic,
            request.max_results,
            request.options,
        )
        if auth_level is AuthLevel.AUTHENTICATED and user_sub:
            try:
                await record_search_usage(
                    user_sub,
                    request_count=1,
                    token_count=_estimate_text_tokens(request.topic),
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
    auth_user: dict = Depends(auth_manager.auth_dependency(QUERY_AUTH_METHODS)),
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

        articles = await _query_pubmed(
            request.topic,
            request.max_results,
            request.options,
        )

        if auth_level is AuthLevel.AUTHENTICATED and user_sub:
            try:
                await record_search_usage(
                    user_sub,
                    request_count=1,
                    token_count=_estimate_text_tokens(request.topic),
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
    "/api/query/policy",
    response_model=SearchDocumentsResp,
    tags=["query", "policy", "legal", "search", "topic"],
    operation_id="query_policy_documents",
)
async def query_policy(
    request: TextRequestPolicy,
    auth_user: dict = Depends(auth_manager.auth_dependency(QUERY_AUTH_METHODS)),
):
    """
    Query US state policy documents by topic.

    Use options.jurisdictions to restrict the search to one or more supported
    state corpora: US-CA, US-TX, US-WA.
    """
    return await _query_policy_endpoint(request, auth_user)


@app.post(
    "/api/query/github",
    response_model=SearchDocumentsResp,
    tags=["query", "github", "repo", "search", "topic"],
    operation_id="query_github_documents",
)
async def query_github(
    request: TextRequestGitHub,
    auth_user: dict = Depends(auth_manager.auth_dependency(QUERY_AUTH_METHODS)),
):
    try:
        auth_level = _resolve_auth_level(auth_user)

        user_sub = auth_user.get("sub")
        if auth_level is AuthLevel.AUTHENTICATED:
            if not user_sub:
                raise HTTPException(
                    status_code=401, detail="Missing user identifier")
        else:
            user_sub = None

        documents = await github_repo.query_github_documents(
            request.topic,
            request.max_results,
            request.options,
        )
        message = None
        warnings = []
        if not documents:
            try:
                pending = await github_repo.count_github_documents_needing_chunks(
                    repos=request.options.repos,
                    branch=request.options.branch,
                )
            except Exception as exc:
                pending = 0
                logger.warning(
                    'GitHub chunk readiness warning unavailable: %s',
                    exc,
                )
            if pending:
                message = github_repo.GITHUB_CHUNKS_NOT_READY_MESSAGE
                warnings.append(
                    f'{pending} synced GitHub documents are waiting for '
                    'background chunk preparation.'
                )

        if auth_level is AuthLevel.AUTHENTICATED and user_sub:
            try:
                await record_search_usage(
                    user_sub,
                    request_count=1,
                    token_count=_estimate_text_tokens(request.topic),
                )
            except UsageLimitExceeded as exc:
                _raise_quota_exception(exc)

        return {
            "documents": documents,
            "message": message,
            "warnings": warnings,
        }
    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            logger.exception('GitHub search failed: %s', e)
        else:
            logger.error('GitHub search failed: %s', e)
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


async def _query_policy_endpoint(
    request: TextRequestPolicy,
    auth_user: dict,
):
    options = request.options.model_copy(deep=True)
    try:
        auth_level = _resolve_auth_level(auth_user)

        user_sub = auth_user.get("sub")
        if auth_level is AuthLevel.AUTHENTICATED:
            if not user_sub:
                raise HTTPException(
                    status_code=401, detail="Missing user identifier")
        else:
            user_sub = None

        documents = await _query_policy_documents(
            request.topic,
            request.max_results,
            options,
        )

        if auth_level is AuthLevel.AUTHENTICATED and user_sub:
            try:
                await record_search_usage(
                    user_sub,
                    request_count=1,
                    token_count=_estimate_text_tokens(request.topic),
                )
            except UsageLimitExceeded as exc:
                _raise_quota_exception(exc)

        return {"documents": documents}

    except HTTPException:
        raise
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            logger.exception('policy search failed: %s', e)
        else:
            logger.error('policy search failed: %s', e)
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.get(
    "/api/github/repos",
    response_model=GitHubRepoBatchResponse,
    tags=["github", "repo", "management"],
    operation_id="list_github_repos",
)
async def list_github_repos(
    auth_user: dict = Depends(
        auth_manager.auth_dependency(MANAGEMENT_AUTH_METHODS)
    ),
):
    del auth_user
    try:
        rows = await github_repo.list_github_repo_sources()
        return {"repos": _serialize_github_repo_rows(rows)}
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            logger.exception('List GitHub repos failed: %s', e)
        else:
            logger.error('List GitHub repos failed: %s', e)
        raise HTTPException(status_code=500, detail=str(e))


@app.post(
    "/api/github/repos",
    response_model=GitHubRepoBatchResponse,
    tags=["github", "repo", "management"],
    operation_id="register_github_repos",
)
async def register_github_repos(
    request: GitHubRepoBatchUpsertRequest,
    auth_user: dict = Depends(
        auth_manager.auth_dependency(MANAGEMENT_AUTH_METHODS)
    ),
):
    del auth_user
    if not request.repos:
        raise HTTPException(status_code=400, detail="repos must be non-empty")
    try:
        rows = await github_repo.register_github_repo_sources(
            [repo.model_dump() for repo in request.repos]
        )
        return {"repos": _serialize_github_repo_rows(rows)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            logger.exception('Register GitHub repos failed: %s', e)
        else:
            logger.error('Register GitHub repos failed: %s', e)
        raise HTTPException(status_code=500, detail=str(e))


@app.delete(
    "/api/github/repos",
    response_model=GitHubRepoDeleteResponse,
    tags=["github", "repo", "management"],
    operation_id="delete_github_repos",
)
async def delete_github_repos(
    request: GitHubRepoBatchDeleteRequest,
    auth_user: dict = Depends(
        auth_manager.auth_dependency(MANAGEMENT_AUTH_METHODS)
    ),
):
    del auth_user
    if not request.repos:
        raise HTTPException(status_code=400, detail="repos must be non-empty")
    try:
        deleted = await github_repo.delete_github_repo_sources(
            [repo.model_dump() for repo in request.repos]
        )
        return {"deleted": _serialize_github_repo_rows(deleted)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as e:
        if os.getenv("DEBUG", "false").lower() == "true":
            logger.exception('Delete GitHub repos failed: %s', e)
        else:
            logger.error('Delete GitHub repos failed: %s', e)
        raise HTTPException(status_code=500, detail=str(e))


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
        policy_tx_cutoff = cutoffs.get("policy_tx_cutoff_date")
        policy_wa_cutoff = cutoffs.get("policy_wa_cutoff_date")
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
            "policy_tx_cutoff_date": policy_tx_cutoff,
            "policy_wa_cutoff_date": policy_wa_cutoff,
            "timezone": cutoffs.get("timezone", "+00:00"),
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
    tags=["get", "markdown", "arxiv", "pubmed", "policy", "github", "plain-text"],
    operation_id="get_markdown_plain",
    response_class=PlainTextResponse,
)
async def get_md_plain(identifier: str):
    """
    Get an article's markdown as plain text by its unified identifier.
    Format examples: 'DOI:10.xxxx/yyyy', 'arXiv:2501.01234',
    'PMCID:PMC10554290', 'PMID:12345678',
    'Policy:US-CA:<document_id>', 'Policy:US-TX:<document_id>',
    'GitHub:<owner>/<repo>@<branch>:<path>', or
    'Policy:US-WA:<document_id>'.
    Returns the markdown content, a redirect, or an error.
    """
    try:
        url, markdown = await get_markdown_by_id(
            identifier,
            return_content=False,
        )
        if url:
            return PlainTextResponse(
                content=f"Content URL: {url}",
                status_code=302,
                headers={"Location": url},
            )
        if markdown:
            return render_markdown(markdown)
        raise HTTPException(
            status_code=404,
            detail=f"Content not found for identifier: {identifier}",
        )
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
    tags=["get", "markdown", "arxiv", "pubmed", "policy", "github", "json"],
    operation_id="get_markdown_json",
    response_model=GetMarkdown,
)
async def get_md_json(identifier: str):
    """
    Get an article's markdown as JSON by its unified identifier.
    Format examples: 'DOI:10.xxxx/yyyy', 'arXiv:2501.01234',
    'PMCID:PMC10554290', 'PMID:12345678',
    'Policy:US-CA:<document_id>', 'Policy:US-TX:<document_id>',
    'GitHub:<owner>/<repo>@<branch>:<path>', or
    'Policy:US-WA:<document_id>'.
    Returns a JSON object with the markdown content.
    """
    try:
        _, markdown = await get_markdown_by_id(identifier, return_content=True)
        if markdown is None:
            raise HTTPException(
                status_code=404,
                detail=f"Content not found for identifier: {identifier}",
            )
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
    "/query/policy",
    query_policy,
    methods=["POST"],
    response_model=SearchDocumentsResp,
    tags=["query", "policy", "legal", "search", "topic"],
    name="query_policy_documents",
)
mcp_app.add_api_route(
    "/query/github",
    query_github,
    methods=["POST"],
    response_model=SearchDocumentsResp,
    tags=["query", "github", "repo", "search", "topic"],
    name="query_github_documents",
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
    tags=["get", "arxiv", "pubmed", "policy", "github", "markdown", "json"],
    name="get_document_markdown",
)
# Generate an MCP server from the separate mcp_app (markdown endpoints hidden from MCP)
mcp_server = FastMCP.from_fastapi(mcp_app)


def build_mcp_http_app():
    _configure_warning_filters()
    mcp_http_app = mcp_server.http_app(path='/')
    internal_path = getattr(mcp_http_app.state, 'path', '/') or '/'
    external_path = _join_path_prefix(MCP_MOUNT_PATH, internal_path)
    mcp_http_app.add_middleware(
        LLMTokenBypassMiddleware,
        allowed_path_prefixes=[external_path],
        allowed_methods={"POST"},
        env_override='LLM_BYPASS_MCP_PATHS',
    )
    return mcp_http_app


def build_iic_a2a_app(a2a_base_url: str):
    _configure_warning_filters()
    document_query_skill = AgentSkill(
        id="document_query_skill",
        name="arXiv / PubMed / policy / GitHub query skill",
        description=(
            "Query arXiv papers, PubMed articles, policy documents, and "
            "GitHub markdown repositories; "
            "get document metadata and markdown content."
        ),
        tags=["arxiv", "paper", "scientific",
              "pubmed", "article", "biomedical", "policy", "legal", "github", "repo"],
        examples=["What is the latest paper on CUDA?"],
        input_modes=["text/plain"],
    )
    public_agent_card = AgentCard(
        name="II-commons arXiv / PubMed / policy / GitHub agent",
        description=(
            "This agent can query arXiv papers, PubMed articles, policy "
            "documents, and synced GitHub repository documents and answer "
            "related questions."
        ),
        version="1.0.0",
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        capabilities=AgentCapabilities(streaming=True),
        skills=[document_query_skill],
    )
    public_agent_card.supported_interfaces.extend([
        AgentInterface(
            protocol_binding='JSONRPC',
            protocol_version='1.0',
            url=a2a_base_url,
        )
    ])
    request_handler = DefaultRequestHandler(
        agent_executor=IICAgentExecutor(),
        task_store=InMemoryTaskStore(),
        agent_card=public_agent_card,
    )
    server = A2AHttpApplication(
        agent_card=public_agent_card,
        http_handler=request_handler,
    )
    ping_interval = server.sse_ping_interval_seconds
    logger.info('A2A SSE ping interval: %ss', ping_interval)
    a2a_app = server.build()
    _install_replay_logging(a2a_app, "IIC-A2A")
    rpc_path = _join_path_prefix(A2A_MOUNT_PATH, DEFAULT_RPC_URL)
    a2a_app.add_middleware(
        A2ABearerAuthMiddleware,
        rpc_path=rpc_path,
        guard_disabled=auth_manager.settings.guard_disabled,
        auth_manager=auth_manager,
    )
    a2a_app.add_middleware(
        LLMTokenBypassMiddleware,
        allowed_path_prefixes=[rpc_path],
        allowed_methods={"POST"},
        env_override='LLM_BYPASS_A2A_PATHS',
    )
    a2a_app.add_middleware(SessionMiddleware, **session_middleware_kwargs)
    return a2a_app


def _default_a2a_card_url(port: int) -> str:
    return build_api_public_url(
        f'{A2A_MOUNT_PATH}/',
        default_root=f'http://localhost:{port}',
    )


def mount_protocol_apps() -> None:
    mounts = {route.path for route in app.router.routes if hasattr(route, 'path')}
    if MCP_MOUNT_PATH not in mounts:
        app.mount(MCP_MOUNT_PATH, mcp_http_app)
    if A2A_MOUNT_PATH not in mounts:
        app.mount(A2A_MOUNT_PATH, a2a_http_app)


def run_uvicorn_server(port: int) -> None:
    _configure_warning_filters()
    logger.info('Starting API server on port %s...', port)
    uvicorn.run(app, host="0.0.0.0", port=port)


mcp_http_app = build_mcp_http_app()
a2a_http_app = build_iic_a2a_app(
    _default_a2a_card_url(int(os.getenv('API_SERVER_PORT', '8081')))
)
mount_protocol_apps()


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

    port = int(os.getenv('API_SERVER_PORT', 8081))
    logger.info(
        'Serving REST, MCP, and A2A on one port with mounts: %s, %s',
        MCP_MOUNT_PATH,
        A2A_MOUNT_PATH,
    )
    run_uvicorn_server(port)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
