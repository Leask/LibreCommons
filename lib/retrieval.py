import asyncio
import functools
import inspect
import io
import json
import logging
import math
import os
import re
import textwrap
import time
import unicodedata

from google.protobuf.json_format import MessageToDict
from PIL import Image, ImageDraw, ImageFont

from uuid import UUID
from collections.abc import Mapping, Sequence
from typing import Any, Literal, Optional, Union
from a2a.server.agent_execution import RequestContext

from lib.db import execute_query, table_name
from lib.document import (
    document_preview_key,
    get_document_cache_bucket,
    public_url_for_key,
)
from lib.env import get_api_public_root
from lib.sql import (
    template_get_query_cache,
    template_upsert_query_cache,
)
from lib.s3 import (
    put_s3_bytes,
    s3_key_exists,
)
from lib.utilitas import fetch_async, url_exists

DEFAULT_RESULTS = 10
MAX_AUTHORS_AND_ORGS = 10
MAX_DISTANCE = 2
MAX_RESULTS = 20
MAX_SCORE = 10
MAX_SUBQUERY_COUNT = 3
SCORING_YEAR_RANGE = 5

STANDARD_DOCUMENT_META_FIELDS = (
    'id',
    'doi',
    'title',
    'abstract',
    'introduction',
    'authors',
    'organizations',
    'categories',
    'publish_date',
    'journal',
    'license',
    'url',
    'url_source',
    'url_markdown',
    'citation_count',
)
EXTENDED_DROP_FIELDS = {'id', '_id', 'hash'}
STANDARD_LIST_META_FIELDS = {'authors', 'organizations', 'categories'}


def pack_document_meta(
    fields: Mapping[str, Any],
    extended: Mapping[str, Any],
) -> dict[str, Any]:
    packed: dict[str, Any] = {}
    for key in STANDARD_DOCUMENT_META_FIELDS:
        if key == 'citation_count':
            packed[key] = fields.get(key) or 0
        elif key in STANDARD_LIST_META_FIELDS:
            packed[key] = fields.get(key) or []
        else:
            packed[key] = fields.get(key) or ''
    standard_keys = set(STANDARD_DOCUMENT_META_FIELDS)
    packed['extended'] = {
        key: value
        for key, value in extended.items()
        if key not in standard_keys and key not in EXTENDED_DROP_FIELDS
    }
    return packed
HYBRID_VECTOR_CONF_FULL_DISTANCE = 0.95
HYBRID_VECTOR_CONF_ZERO_DISTANCE = 1.18
HYBRID_BM25_WEIGHT = 0.6
HYBRID_SEMANTIC_SCORE_MAX = 1.0 + HYBRID_BM25_WEIGHT

logger = logging.getLogger(__name__)
QUERY_CACHE_TABLE = table_name('sys_cache')
_query_cache_storage_ready = False
_query_cache_storage_lock = asyncio.Lock()


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)

IdentifierSource = Literal['arxiv', 'pubmed', 'policy', 'doi', 'github']
IdentifierType = Literal[
    'id',
    'pmid',
    'pmcid',
    'doi',
    'doc_id',
    'repo_path',
]
DOI_PATTERN = re.compile(r'10\.\d{4,9}/[^\s,]+', re.IGNORECASE)
TopicInput = Union[str, Sequence[str]]

# # Initialize vector search:
# MIN_COSINE_SIMILARITY = 0.65
# # 1. Cosine Distance = 1 - Similarity:
# COSINE_DISTANCE_THRESHOLD = 1 - MIN_COSINE_SIMILARITY
# # 2. get Euclidean Distance (L2 = sqrt(2 * Cosine_Distance)):
# MAX_L2_DISTANCE = round((math.sqrt(2 * COSINE_DISTANCE_THRESHOLD)) * 100) / 100

def timeit(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        start_time = time.perf_counter()
        if inspect.iscoroutinefunction(func):
            async def async_wrapper():
                result = await func(*args, **kwargs)
                end_time = time.perf_counter()
                print(
                    f"Function {func.__name__!r} executed in {end_time - start_time:.4f}s")
                return result
            return async_wrapper()
        else:
            result = func(*args, **kwargs)
            end_time = time.perf_counter()
            print(
                f"Function {func.__name__!r} executed in {end_time - start_time:.4f}s")
            return result
    return wrapper


def pack_max_score(values):
    numeric_values = [
        value for value in values if isinstance(value, (int, float))
    ]
    if not numeric_values:
        return 'N/A'
    return f'{max(numeric_values):.4f}'


def hybrid_vector_similarity(distance: float | None) -> float:
    if distance is None:
        return 0.0
    vector_sim = 1.0 - ((float(distance) * float(distance)) / 2.0)
    return max(0.0, vector_sim)


def hybrid_vector_conf(distance: float | None) -> float:
    if distance is None:
        return 0.0
    value = float(distance)
    if value <= HYBRID_VECTOR_CONF_FULL_DISTANCE:
        return 1.0
    if value >= HYBRID_VECTOR_CONF_ZERO_DISTANCE:
        return 0.0
    return (
        HYBRID_VECTOR_CONF_ZERO_DISTANCE - value
    ) / (
        HYBRID_VECTOR_CONF_ZERO_DISTANCE
        - HYBRID_VECTOR_CONF_FULL_DISTANCE
    )


def hybrid_vector_component(distance: float | None) -> float:
    vector_sim = hybrid_vector_similarity(distance)
    if vector_sim <= 0.0:
        return 0.0
    return hybrid_vector_conf(distance) * math.sqrt(vector_sim)


@timeit
async def perform_embedding_search(
    vector, v_search_tmpl_builder, table_name, ext_args={},
):
    """Performs embedding search asynchronously."""
    if not vector:  # Handle empty response from text_encode
        print("Warning: Embedding response was empty.")
        return []
    sql, values = v_search_tmpl_builder(table_name, vector, **ext_args)
    return await execute_query(sql, values, access_mode='read')


@timeit
async def perform_bm25_search(
    keywords, bm25_search_tmpl_builder, table_name, ext_args={},
):
    """Performs BM25 search asynchronously."""
    sql, values = bm25_search_tmpl_builder(
        table_name, keywords, **ext_args)
    return await execute_query(sql, values, access_mode='read')


def _pack_cached_result(result, query_key: dict, pack_func=None):
    if result:
        print(f"🔍 Query cache hit: {query_key}")
        data = result[0]['result']
        if pack_func:
            return pack_resp_for_agent(data, pack_func)
        return data
    print(f"🔍 Query cache miss: {query_key}")
    return None


async def ensure_query_cache_storage() -> None:
    global _query_cache_storage_ready
    if _query_cache_storage_ready:
        return

    async with _query_cache_storage_lock:
        if _query_cache_storage_ready:
            return

        statements = [
            'CREATE EXTENSION IF NOT EXISTS citext',
            'CREATE SCHEMA IF NOT EXISTS commons',
            f"""
            CREATE TABLE IF NOT EXISTS {QUERY_CACHE_TABLE} (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                query public.citext NOT NULL,
                result jsonb NOT NULL,
                touched_at timestamptz NOT NULL DEFAULT now()
            )
            """,
            f"""
            CREATE UNIQUE INDEX IF NOT EXISTS sys_cache__query__uidx
            ON {QUERY_CACHE_TABLE} (query)
            """,
            f"""
            CREATE INDEX IF NOT EXISTS sys_cache__touched_at__idx
            ON {QUERY_CACHE_TABLE} (touched_at DESC, id DESC)
            """,
        ]
        for statement in statements:
            await execute_query(statement, access_mode='primary')

        _query_cache_storage_ready = True


async def query_cache_async(query_key: dict, pack_func=None):
    await ensure_query_cache_storage()
    cache_sql, cache_values = template_get_query_cache(
        QUERY_CACHE_TABLE,
        pack_query_key(query_key),
    )
    result = await execute_query(cache_sql, cache_values)
    return _pack_cached_result(result, query_key, pack_func)


async def upsert_cache_async(query_key: dict, result: any, debug=False):
    await ensure_query_cache_storage()
    print("🔍 Update query cache for: ", query_key)
    if debug:
        print("[DEBUG] Final results payload:")
        print(json.dumps(result, indent=2))
    cache_sql, cache_values = template_upsert_query_cache(
        QUERY_CACHE_TABLE,
        pack_query_key(query_key),
        result,
    )
    try:
        await execute_query(cache_sql, cache_values)
    except Exception as e:
        print(f"Error: {e}")


def _normalize_arxiv_id(id_value: str) -> str:
    arxiv_id = str(id_value).strip().lower()
    if not re.match(
        r'^(\d{4}\.\d{4,5}|[a-z][-a-z]*(\.[-a-z]+)?/\d{7}|\d{7})$',
        arxiv_id,
    ):
        raise ValueError(f'Invalid arXiv id: {id_value}')
    return arxiv_id


def normalize_doi(value: object) -> str:
    """Return the first clean DOI in a source value, or an empty string."""
    text = str(value or '').strip()
    if not text:
        return ''
    match = DOI_PATTERN.search(text)
    if not match:
        return ''
    return match.group(0).rstrip('.,;')


def normalize_tool_start_date(value: int | str | None) -> int | None:
    if value in (None, ''):
        return None
    digits = ''.join(ch for ch in str(value).strip() if ch.isdigit())
    if not digits:
        return None
    digits = digits[:8].ljust(8, '0')
    year = digits[:4]
    month = digits[4:6]
    day = digits[6:8]
    if month == '01':
        month = '00'
        day = '00'
    elif day == '01':
        day = '00'
    return int(f'{year}{month}{day}')


def normalize_tool_end_date(value: int | str | None) -> int | None:
    if value in (None, ''):
        return None
    digits = ''.join(ch for ch in str(value).strip() if ch.isdigit())
    if not digits:
        return None
    return int(digits[:8].ljust(8, '0'))


def _normalize_pubmed_pmcid(id_value: str) -> str:
    pmcid = str(id_value).strip()
    if pmcid.upper().startswith('PMC'):
        pmcid = pmcid[3:]
    pmcid = pmcid.split('.', 1)[0].strip()
    if not pmcid or not pmcid.isdigit():
        raise ValueError(f'Invalid PubMed PMCID: {id_value}')
    return pmcid


def _normalize_pubmed_pmid(id_value: str) -> str:
    pmid = str(id_value).strip()
    if pmid.upper().startswith('PM:'):
        pmid = pmid[3:]
    elif pmid.upper().startswith('PM'):
        pmid = pmid[2:]
    pmid = pmid.strip()
    if not pmid or not pmid.isdigit():
        raise ValueError(f'Invalid PubMed PM identifier: {id_value}')
    return pmid


def _normalize_github_repo_path(id_value: str) -> str:
    value = str(id_value or '').strip()
    if not value:
        raise ValueError('Invalid GitHub identifier: empty repo/path value')
    repo_ref, separator, path = value.partition(':')
    if not separator:
        raise ValueError(
            'GitHub identifiers must be github:<owner>/<repo>@<branch>:<path>'
        )
    repo_spec, ref_separator, branch = repo_ref.partition('@')
    owner, slash, repo = repo_spec.strip().strip('/').partition('/')
    normalized_path = path.strip().lstrip('/')
    if (
        not ref_separator
        or not slash
        or not owner.strip()
        or not repo.strip()
        or not branch.strip()
        or not normalized_path
    ):
        raise ValueError(
            'GitHub identifiers must be github:<owner>/<repo>@<branch>:<path>'
        )
    return (
        f'{owner.strip().lower()}/{repo.strip().lower()}'
        f'@{branch.strip()}:{normalized_path}'
    )


def normalize_identifier(
        source: IdentifierSource,
        id_type: IdentifierType,
        id_value: str
) -> Union[str, int]:
    if source == 'arxiv' and id_type == 'id':
        return _normalize_arxiv_id(id_value)
    if source == 'pubmed' and id_type == 'id':
        return _normalize_pubmed_pmcid(id_value)
    if source == 'pubmed' and id_type == 'pmcid':
        return _normalize_pubmed_pmcid(id_value)
    if source == 'pubmed' and id_type == 'pmid':
        return _normalize_pubmed_pmid(id_value)
    if source == 'pubmed' and id_type == 'doi':
        return normalize_doi(id_value)
    if source == 'doi' and id_type == 'doi':
        doi = normalize_doi(id_value)
        if not doi:
            raise ValueError(f'Invalid DOI: {id_value}')
        return doi
    if source == 'policy' and id_type == 'doc_id':
        return str(UUID(str(id_value)))
    if source == 'github' and id_type == 'repo_path':
        return _normalize_github_repo_path(id_value)
    raise ValueError(f"Unsupported id_type: {id_type}")


def parse_identifier(identifier: str) -> tuple[IdentifierSource, IdentifierType, str]:
    if not identifier:
        raise ValueError('Identifier must be non-empty')

    parts = identifier.split(':', 2)
    source = parts[0].lower()

    if source == 'arxiv':
        if len(parts) == 2:
            id_type = 'id'
            value = parts[1].strip()
        else:
            raise ValueError(
                'arXiv identifiers must be arxiv:<id>. '
                'Use doi:<doi> for DOI lookup.'
            )
    elif source in {'pmcid', 'pmid'}:
        if len(parts) != 2:
            raise ValueError(
                'PubMed identifiers must be PMCID:PMC<pmcid> '
                'or PMID:<pmid>'
            )
        value = parts[1].strip()
        if source == 'pmcid':
            id_type = 'pmcid'
        else:
            id_type = 'pmid'
        source = 'pubmed'
    elif source == 'pubmed':
        raise ValueError(
            'PubMed identifiers must be PMCID:PMC<pmcid> or PMID:<pmid>'
        )
    elif source == 'doi':
        id_type = 'doi'
        value = identifier[4:].strip()
    elif source == 'policy':
        supported_policy_codes = {'us-ca', 'us-tx', 'us-wa'}
        if len(parts) != 3 or parts[1].lower() not in supported_policy_codes:
            raise ValueError(
                'Policy identifiers must be '
                'policy:<us-ca|us-tx|us-wa>:<document_id>'
            )
        source = 'policy'
        id_type = 'doc_id'
        value = parts[2].strip()
    elif source == 'github':
        if len(parts) != 3:
            raise ValueError(
                'GitHub identifiers must be '
                'github:<owner>/<repo>@<branch>:<path>'
            )
        id_type = 'repo_path'
        value = f'{parts[1].strip()}:{parts[2].strip()}'
    else:
        raise ValueError(f'Unsupported identifier source: {source}')
    if not value:
        raise ValueError('Identifier value must be non-empty')
    return source, id_type, normalize_identifier(source, id_type, value)


def pack_query_key(query: any) -> str:
    return json.dumps(query, sort_keys=True).strip().lower()


def normalize_topic_items(topic: TopicInput) -> list[str]:
    """Normalize a user or agent topic into query phrases."""
    if isinstance(topic, str):
        items = [topic]
    elif isinstance(topic, Sequence) and not isinstance(
        topic,
        (bytes, bytearray),
    ):
        items = [str(item) for item in topic]
    else:
        raise ValueError('topic must be a string or list of strings')

    normalized: list[str] = []
    seen: set[str] = set()
    for item in items:
        value = str(item or '').strip()
        if not value:
            continue
        key = value.lower()
        if key in seen:
            continue
        seen.add(key)
        normalized.append(value)
        if len(normalized) >= MAX_SUBQUERY_COUNT:
            break
    if not normalized:
        raise ValueError('topic must include at least one non-empty item')
    return normalized


def topic_query_text(items: Sequence[str]) -> str:
    return ', '.join(normalize_topic_items(items))


def unaccent(text: str) -> str:
    # NFD = Canonical Decomposition (把重音符拆出來)
    nfkd_form = unicodedata.normalize("NFD", text or "")
    # 過濾掉類別是「Mn」(Mark, Nonspacing) 的字元 = 各種重音符號
    return "".join(c for c in nfkd_form if unicodedata.category(c) != "Mn")


def is_valid_uuid(uuid_string: str) -> bool:
    """Check if a string is a valid UUID format."""
    if not uuid_string:
        return False
    uuid_pattern = r'^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
    return bool(re.match(uuid_pattern, uuid_string, re.IGNORECASE))


def parse_request(context: RequestContext):
    """Parse RequestContext into (input_text, input_data, is_streaming, session_id, llm_api_key)."""
    input_text, input_data = None, None
    is_streaming = False
    session_id = None
    llm_api_key = None

    # Get session ID from context_id (conversation context) or task_id
    session_id = context.context_id or context.task_id

    # Validate session_id format if present
    if session_id and not is_valid_uuid(session_id):
        raise ValueError(
            f"Invalid session_id format: {session_id}. Expected UUID format.")

    # Check whether the request arrived through the streaming RPC method.
    config = context.configuration
    call_context = context.call_context
    method = None
    if call_context and isinstance(getattr(call_context, 'state', None), dict):
        method = call_context.state.get('method')
    is_streaming = method in {'SendStreamingMessage', 'SubscribeToTask'}

    metadata = context.metadata
    if metadata and 'streaming' in metadata:
        is_streaming = metadata.get('streaming', False)

    if call_context and isinstance(getattr(call_context, "state", None), dict):
        state = call_context.state
        headers = state.get("headers") or {}

        header_token = None
        header_getter = headers.get if hasattr(headers, "get") else None

        header_names = (
            'AZURE_OPENAI_API_KEY',
            'azure_openai_api_key',
            'OPENAI_API_KEY',
            'openai_api_key',
        )

        if isinstance(headers, Mapping):
            for header_name in header_names:
                header_token = headers.get(header_name)
                if header_token:
                    break
            if header_token is None:
                for key, value in headers.items():
                    if not isinstance(key, str):
                        continue
                    normalized_key = key.lower().replace('-', '_')
                    if normalized_key in {
                        'azure_openai_api_key',
                        'openai_api_key',
                    }:
                        header_token = value
                        break
        elif callable(header_getter):
            for header_name in header_names:
                header_token = header_getter(header_name)
                if header_token:
                    break

        if isinstance(header_token, (list, tuple)):
            header_token = header_token[0] if header_token else None

        if isinstance(header_token, str):
            header_token = header_token.strip() or None

        if header_token:
            llm_api_key = header_token

    if not llm_api_key:
        env_token = None
        for env_name in (
            'AZURE_OPENAI_API_KEY',
            'OPENAI_API_KEY',
        ):
            candidate = os.getenv(env_name)
            if isinstance(candidate, str):
                candidate = candidate.strip() or None
            if candidate:
                env_token = candidate
                break
        llm_api_key = env_token

    print(f'[USER]: streaming={is_streaming}, session_id={session_id}')
    for part in context.message.parts:
        content_kind = part.WhichOneof('content')
        if content_kind == 'data':
            payload = MessageToDict(part.data)
            input_data = (
                payload if isinstance(payload, dict)
                else {'value': payload}
            )
            break
        if content_kind == 'text':
            input_text = part.text
            break
    return input_text, input_data, is_streaming, session_id, llm_api_key


async def download_resource(
    url: str,
    timeout: float = 30.0,
    *,
    rate_limit_key: Optional[str] = None,
    rate_limit_seconds: Optional[float] = None,
) -> Union[str, bytes]:
    response = await fetch_async(
        url,
        timeout=timeout,
        rate_limit_key=rate_limit_key,
        rate_limit_seconds=rate_limit_seconds,
    )
    content_type = response.headers.get('Content-Type', '').lower()
    if (
        'application/pdf' in content_type
        or 'image/' in content_type
        or 'application/octet-stream' in content_type
    ):
        return response.content
    return response.text


def get_public_base_url() -> str:
    return get_api_public_root('http://127.0.0.1:8081')


def _preview_resource_path(*parts: str) -> str:
    repo_root = os.path.dirname(os.path.dirname(__file__))
    candidates = (
        os.path.join(repo_root, 'resources', *parts),
        os.path.join(repo_root, 'api', 'resources', *parts),
    )
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[0]


async def cached_public_markdown_preview_url(
    standard_id: str,
) -> str | None:
    try:
        public_url = public_url_for_key(document_preview_key(standard_id))
    except Exception as exc:
        logger.warning(
            'Unable to build public preview URL for %s: %s',
            standard_id,
            exc,
        )
        return None
    if await url_exists(public_url, timeout=(1.5, 3.0)):
        return public_url
    return None


def pack_resp_for_agent(res, pack_func):
    for i in range(len(res)):
        row = pack_func(res[i])
        for key in res[i]:
            if key.endswith('_score') \
                    or key.endswith('_distance') \
                    or key.endswith('_similarity'):
                row['extended'][key] = res[i][key]
        res[i] = row
    return res

def _generate_markdown_preview_sync(
    standard_id: str,
    markdown_text: str,
    refresh: bool = False,
) -> str:
    """
    Generates a PNG preview of the given markdown text.
    The image is 1200x628, with content centered in a 628x628 square.
    The background is dark, and the content area is white (document style).
    Returns the public URL of the generated preview image.
    """
    bucket_name = get_document_cache_bucket()
    blob_path = document_preview_key(standard_id)
    preview_endpoint = (
        os.getenv('COMMONS_DOCUMENT_CACHE_ENDPOINT', '').strip()
        or os.getenv('AWS_ENDPOINT_URL_S3', '').strip()
        or None
    )
    public_url = public_url_for_key(blob_path, bucket=bucket_name)

    if not refresh and s3_key_exists(
        bucket_name,
        blob_path,
        endpoint_url=preview_endpoint,
    ):
        print(f"🔍 Preview cache hit: {public_url}")
        return public_url

    # Proceed with generation
    IMG_W, IMG_H = 1200, 628
    CONTENT_SIZE = 628
    PADDING = 40

    # Default Colors
    BG_COLOR = (30, 30, 30)   # Dark Gray
    DOC_COLOR = (255, 255, 255)  # White
    TEXT_COLOR = (0, 0, 0)      # Black

    # Load Logo and determine BG color
    logo = None
    try:
        logo_path = _preview_resource_path('preview_logo_bar.png')
        if os.path.exists(logo_path):
            logo = Image.open(logo_path)
            # Get the color of the first pixel for the background
            # Ensure we are getting RGB values (ignore alpha for bg color if possible, or handle RGBA)
            pixel_color = logo.getpixel((0, 0))
            if isinstance(pixel_color, int):  # Grayscale
                BG_COLOR = (pixel_color, pixel_color, pixel_color)
            elif len(pixel_color) >= 3:
                BG_COLOR = pixel_color[:3]
    except Exception as e:
        print(f"Warning: Failed to load logo for color sampling: {e}")

    # Calculate box position (centered)
    BOX_X = (IMG_W - CONTENT_SIZE) // 2
    BOX_Y = (IMG_H - CONTENT_SIZE) // 2

    # Create background
    img = Image.new('RGB', (IMG_W, IMG_H), color=BG_COLOR)

    # Add Background Overlay
    try:
        bg_overlay_path = _preview_resource_path('preview_bg.png')
        if os.path.exists(bg_overlay_path):
            bg_overlay = Image.open(bg_overlay_path)
            # Resize to cover the entire image if needed
            if bg_overlay.width != IMG_W or bg_overlay.height != IMG_H:
                bg_overlay = bg_overlay.resize(
                    (IMG_W, IMG_H), Image.Resampling.LANCZOS)

            if bg_overlay.mode == 'RGBA':
                img.paste(bg_overlay, (0, 0), bg_overlay)
            else:
                img.paste(bg_overlay, (0, 0))
    except Exception as e:
        print(f"Warning: Failed to add background overlay: {e}")

    draw = ImageDraw.Draw(img)

    # Draw white document box
    draw.rectangle(
        [(BOX_X, BOX_Y), (BOX_X + CONTENT_SIZE, BOX_Y + CONTENT_SIZE)],
        fill=DOC_COLOR
    )

    # Font loading logic
    title_font_size = 24
    body_font_size = 18  # Smaller body font

    regular_font_path = _preview_resource_path(
        'fonts',
        'LiberationSerif-Regular.ttf',
    )
    bold_font_path = _preview_resource_path(
        'fonts',
        'LiberationSerif-Bold.ttf',
    )

    try:
        title_font = ImageFont.truetype(bold_font_path, title_font_size)
    except IOError:
        print(
            f"Warning: Could not load bold font at {bold_font_path}, falling back to default.")
        title_font = ImageFont.load_default()

    try:
        body_font = ImageFont.truetype(regular_font_path, body_font_size)
    except IOError:
        print(
            f"Warning: Could not load regular font at {regular_font_path}, falling back to default.")
        body_font = ImageFont.load_default()

    # Text wrapping logic
    max_line_width = CONTENT_SIZE - (2 * PADDING)

    raw_lines = markdown_text.split('\n')
    rendered_lines = []  # Tuple (text, font)

    for i, paragraph in enumerate(raw_lines):
        # Determine font for this paragraph
        # First line is Title (Bold, Larger/Same), others Body (Regular, Smaller)
        if i == 0:
            current_font = title_font
        else:
            current_font = body_font

        # Simple wrapping
        words = paragraph.split()
        if not words:
            rendered_lines.append(("", current_font))
            continue

        current_line = []
        for word in words:
            test_line = ' '.join(current_line + [word])
            # Check width
            try:
                width = current_font.getlength(test_line)
            except AttributeError:
                # Fallback for older Pillow
                width = draw.textlength(test_line, font=current_font)

            if width <= max_line_width:
                current_line.append(word)
            else:
                if current_line:
                    rendered_lines.append(
                        (' '.join(current_line), current_font))
                    current_line = [word]
                else:
                    # Word is too long
                    rendered_lines.append((word, current_font))
                    current_line = []
        if current_line:
            rendered_lines.append((' '.join(current_line), current_font))

    # Draw text
    current_y = BOX_Y + PADDING

    text_color = (0, 0, 0)

    for line_text, font_to_use in rendered_lines:
        # Estimate line height
        try:
            ascent, descent = font_to_use.getmetrics()
            line_height = ascent + descent + 8
        except AttributeError:
            line_height = font_to_use.size * \
                1.5 if hasattr(font_to_use, 'size') else 20

        if current_y + line_height > BOX_Y + CONTENT_SIZE - PADDING - 40:  # Leave space for logo
            break  # Truncate

        draw.text((BOX_X + PADDING, current_y), line_text,
                  font=font_to_use, fill=text_color)
        current_y += line_height

    # Add Logo Bar if loaded
    if logo:
        try:
            # Center at bottom with NO padding
            logo_x = (IMG_W - logo.width) // 2
            logo_y = IMG_H - logo.height

            # If the logo has transparency, use alpha_composite or paste with mask
            if logo.mode == 'RGBA':
                img.paste(logo, (logo_x, logo_y), logo)
            else:
                img.paste(logo, (logo_x, logo_y))
        except Exception as e:
            print(f"Warning: Failed to add logo bar: {e}")

    # Save to BytesIO instead of file
    img_byte_arr = io.BytesIO()
    img.save(img_byte_arr, format='PNG')
    img_byte_arr.seek(0)
    file_data = img_byte_arr.getvalue()

    # Upload to S3-compatible storage
    try:
        put_s3_bytes(
            bucket_name,
            blob_path,
            file_data,
            'image/png',
            create_bucket_on_missing=True,
            endpoint_url=preview_endpoint,
        )
        return public_url
    except Exception as e:
        raise Exception(f"Error uploading preview image: {e}") from e


async def generate_markdown_preview(
    standard_id: str,
    markdown_text: str,
    refresh: bool = False,
) -> str:
    return await asyncio.to_thread(
        _generate_markdown_preview_sync,
        standard_id,
        markdown_text,
        refresh,
    )


__all__ = [
    "DEFAULT_RESULTS",
    "MAX_AUTHORS_AND_ORGS",
    "MAX_DISTANCE",
    # "MAX_L2_DISTANCE",
    "MAX_RESULTS",
    "MAX_SCORE",
    "MAX_SUBQUERY_COUNT",
    "SCORING_YEAR_RANGE",
    "download_resource",
    "cached_public_markdown_preview_url",
    "generate_markdown_preview",
    "get_public_base_url",
    "hybrid_vector_component",
    "is_valid_uuid",
    "normalize_doi",
    "normalize_identifier",
    "normalize_tool_end_date",
    "normalize_tool_start_date",
    "normalize_topic_items",
    "pack_document_meta",
    "pack_max_score",
    "pack_resp_for_agent",
    "parse_identifier",
    "parse_request",
    "perform_bm25_search",
    "perform_embedding_search",
    "query_cache_async",
    "topic_query_text",
    "unaccent",
    "upsert_cache_async",
    "url_exists",
]
