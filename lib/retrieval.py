import asyncio
import functools
import hashlib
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
from google.cloud import storage
from PIL import Image, ImageDraw, ImageFont

from uuid import UUID
from collections.abc import Mapping
from typing import Literal, Union
from a2a.server.agent_execution import RequestContext

from lib.db import execute_query
from lib.gcs import get_public_blob_path_and_url
from lib.schema import table_name
from lib.utilitas import fetch_async, url_exists

DEFAULT_RESULTS = 10
MAX_AUTHORS_AND_ORGS = 10
MAX_DISTANCE = 2
MAX_RERANK_INPUT_LEN = 50
MIN_RERANK_INPUT_LEN = 20
MAX_RESULTS = 20
MAX_SCORE = 10
MAX_SUBQUERY_COUNT = 3
RERANK_FACTOR = 2.0
SCORING_YEAR_RANGE = 5
HYBRID_VECTOR_CONF_FULL_DISTANCE = 0.95
HYBRID_VECTOR_CONF_ZERO_DISTANCE = 1.18
HYBRID_BM25_WEIGHT = 0.6
HYBRID_SEMANTIC_SCORE_MAX = 1.0 + HYBRID_BM25_WEIGHT

logger = logging.getLogger(__name__)
QUERY_CACHE_TABLE = table_name('sys_cache')


def print(*parts, sep=' ', end='', flush=False):  # type: ignore[override]
    del flush
    message = sep.join(str(part) for part in parts)
    if end:
        message = f'{message}{end}'
    logger.info(message)

IdentifierSource = Literal['arxiv', 'pubmed', 'policy_ca']
IdentifierType = Literal[
    'id',
    'pmid',
    'pmcid',
    'doi',
    'doc_id',
]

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


def get_rerank_input_limit(final_k: int) -> int:
    target = max(1, int(final_k or 0))
    expanded = max(
        MIN_RERANK_INPUT_LEN,
        int(target * RERANK_FACTOR),
    )
    return min(MAX_RERANK_INPUT_LEN, expanded)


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


def hybrid_vector_component_sql(
    distance_expr: str = 'vector_distance',
    vector_sim_expr: str = 'vector_sim',
) -> str:
    full_distance = f'{HYBRID_VECTOR_CONF_FULL_DISTANCE:.2f}'
    zero_distance = f'{HYBRID_VECTOR_CONF_ZERO_DISTANCE:.2f}'
    return (
        'COALESCE(\n'
        '        (\n'
        '            CASE\n'
        f'                WHEN {distance_expr} <= {full_distance}::real\n'
        '                    THEN 1.0::double precision\n'
        f'                WHEN {distance_expr} >= {zero_distance}::real\n'
        '                    THEN 0.0::double precision\n'
        '                ELSE (\n'
        f'                    {zero_distance}::double precision\n'
        f'                        - {distance_expr}::double precision\n'
        '                ) / (\n'
        f'                    {zero_distance}::double precision\n'
        f'                        - {full_distance}::double precision\n'
        '                )\n'
        '            END\n'
        '        ) * COALESCE(\n'
        f'            SQRT({vector_sim_expr}),\n'
        '            0.0::double precision\n'
        '        ),\n'
        '        0.0::double precision\n'
        '        )'
    )


def hybrid_bm25_component_sql(
    bm25_norm_expr: str = 'bm25_norm',
    *,
    weight: float = HYBRID_BM25_WEIGHT,
) -> str:
    return (
        f'{weight:.1f}::double precision * COALESCE('
        f'{bm25_norm_expr}::double precision, '
        '0.0::double precision)'
    )


def hybrid_semantic_score_sql(
    vector_component_expr: str,
    bm25_component_expr: str,
) -> str:
    # Normalize the combined semantic score into roughly [0, 1] before
    # adding any auxiliary priors such as recency. This keeps recency as
    # a bounded tie-breaker instead of letting it compete with raw
    # hybrid magnitudes directly.
    return (
        '(\n'
        f'            ({vector_component_expr})\n'
        f'                + ({bm25_component_expr})\n'
        '        ) / '
        f'{HYBRID_SEMANTIC_SCORE_MAX:.1f}::double precision'
    )


def hybrid_linear_recency_score_sql(
    published_on_expr: str,
    *,
    window_days: int,
) -> str:
    capped_window_days = max(1, int(window_days))
    elapsed_days_sql = f"""LEAST(
        GREATEST(
            (CURRENT_DATE - {published_on_expr})::double precision,
            0.0::double precision
        ),
        {capped_window_days}::double precision
    )"""
    return f"""CASE
        WHEN {published_on_expr} IS NULL THEN 0.0::double precision
        ELSE GREATEST(
            0.0::double precision,
            1.0::double precision - (
                {elapsed_days_sql}
                    / {capped_window_days}::double precision
            )
        )
    END"""


def hybrid_weighted_fusion_sql(
    semantic_score_expr: str,
    recency_score_expr: str,
    *,
    semantic_weight: float,
    recency_weight: float,
) -> str:
    # Recency is a bounded prior, not a replacement for semantic
    # relevance. Keep the semantic path dominant and let recency act as
    # a mild ordering bias inside otherwise relevant candidates.
    return (
        f'{semantic_weight:.2f}::double precision * '
        f'({semantic_score_expr})\n'
        f'                + {recency_weight:.2f}::double precision * '
        f'({recency_score_expr})'
    )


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


def template_upsert_query_cache(query: any, result: any) -> tuple:
    sql = f"""INSERT INTO {QUERY_CACHE_TABLE} (query, result, touched_at) VALUES (%s, %s::jsonb, NOW())
        ON CONFLICT (query) DO UPDATE SET result = EXCLUDED.result, touched_at = NOW()"""
    return sql, (pack_query_key(query), json.dumps(result))


def template_get_query_cache(query: any) -> tuple:
    sql = f"""SELECT result FROM {QUERY_CACHE_TABLE} WHERE query = %s AND touched_at > NOW() - INTERVAL '1 week'"""
    return sql, (pack_query_key(query),)


def _pack_cached_result(result, query_key: dict, pack_func=None):
    if result:
        print(f"🔍 Query cache hit: {query_key}")
        data = result[0]['result']
        if pack_func:
            return pack_resp_for_agent(data, pack_func)
        return data
    print(f"🔍 Query cache miss: {query_key}")
    return None


async def query_cache_async(query_key: dict, pack_func=None):
    cache_sql, cache_values = template_get_query_cache(query_key)
    result = await execute_query(cache_sql, cache_values)
    return _pack_cached_result(result, query_key, pack_func)


async def upsert_cache_async(query_key: dict, result: any, debug=False):
    print("🔍 Update query cache for: ", query_key)
    if debug:
        print("[DEBUG] Final results payload:")
        print(json.dumps(result, indent=2))
    cache_sql, cache_values = template_upsert_query_cache(query_key, result)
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


def _normalize_arxiv_doi(id_value: str) -> str:
    doi = str(id_value).strip()
    doi = re.sub(r'^https?://(?:dx\.)?doi\.org/', '', doi, flags=re.I)
    doi = re.sub(r'^doi:\s*', '', doi, flags=re.I)
    if not re.match(r'^10\.\S+/\S+$', doi):
        raise ValueError(f'Invalid arXiv DOI: {id_value}')
    return doi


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
    if pmid.upper().startswith('PMID:'):
        pmid = pmid[5:]
    elif pmid.upper().startswith('PMID'):
        pmid = pmid[4:]
    pmid = pmid.strip()
    if not pmid or not pmid.isdigit():
        raise ValueError(f'Invalid PubMed PMID: {id_value}')
    return pmid


def normalize_identifier(
        source: IdentifierSource,
        id_type: IdentifierType,
        id_value: str
) -> Union[str, int]:
    if source == 'arxiv' and id_type == 'id':
        return _normalize_arxiv_id(id_value)
    if source == 'arxiv' and id_type == 'doi':
        return _normalize_arxiv_doi(id_value)
    if source == 'pubmed' and id_type == 'id':
        return _normalize_pubmed_pmcid(id_value)
    if source == 'pubmed' and id_type == 'pmcid':
        return _normalize_pubmed_pmcid(id_value)
    if source == 'pubmed' and id_type == 'pmid':
        return _normalize_pubmed_pmid(id_value)
    if source == 'pubmed' and id_type == 'doi':
        return str(id_value).strip()
    if source == 'policy_ca' and id_type == 'doc_id':
        return str(UUID(str(id_value)))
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
        elif len(parts) == 3 and parts[1].lower() == 'doi':
            id_type = 'doi'
            value = parts[2].strip()
        else:
            raise ValueError(
                'arXiv identifiers must be arxiv:<id> or arxiv:doi:<doi>'
            )
    elif source == 'pubmed':
        if len(parts) != 2:
            raise ValueError(
                'PubMed identifiers must be pubmed:PMC<pmcid> or '
                'pubmed:PMID<pmid>'
            )
        value = parts[1].strip()
        upper_value = value.upper()
        if upper_value.startswith('PMC'):
            id_type = 'pmcid'
        elif upper_value.startswith('PMID'):
            id_type = 'pmid'
        else:
            raise ValueError(
                'PubMed identifiers must use a PMC or PMID prefix'
            )
    elif source == 'policy':
        if len(parts) != 3 or parts[1].lower() != 'us-ca':
            raise ValueError(
                'Policy identifiers must be '
                'policy:us-ca:<document_id>'
            )
        source = 'policy_ca'
        id_type = 'doc_id'
        value = parts[2].strip()
    else:
        raise ValueError(f'Unsupported identifier source: {source}')
    if not value:
        raise ValueError('Identifier value must be non-empty')
    return source, id_type, normalize_identifier(source, id_type, value)


def pack_query_key(query: any) -> str:
    return json.dumps(query, sort_keys=True).strip().lower()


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
    base = os.getenv('NEXT_PUBLIC_BASE_URL') or 'http://127.0.0.1:8080'
    return base.rstrip('/')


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
    markdown_text: str,
    refresh: bool = False,
) -> str:
    """
    Generates a PNG preview of the given markdown text.
    The image is 1200x628, with content centered in a 628x628 square.
    The background is dark, and the content area is white (document style).
    Returns the google storage public url of the generated file.
    """
    bucket_name = os.getenv("GOOGLE_CLOUD_STORAGE_BUCKET")
    if not bucket_name:
        raise EnvironmentError(
            "GOOGLE_CLOUD_STORAGE_BUCKET environment variable is not set.")

    # Calculate Hash for Caching
    # format: preview + markdown_text
    hash_input = f"preview: {markdown_text}"
    sha256_hash = hashlib.sha256(hash_input.encode('utf-8')).hexdigest()

    # Check GCS Cache
    storage_client = storage.Client()
    bucket = storage_client.bucket(bucket_name)
    blob_path, public_url = get_public_blob_path_and_url(
        bucket_name,
        sha256_hash,
        'png',
        prefix='public/image_cache',
    )
    blob = bucket.blob(blob_path)

    if not refresh and blob.exists():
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
        logo_path = os.path.join(os.path.dirname(os.path.dirname(
            __file__)), 'resources', 'preview_logo_bar.png')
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
        bg_overlay_path = os.path.join(os.path.dirname(
            os.path.dirname(__file__)), 'resources', 'preview_bg.png')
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

    regular_font_path = os.path.join(os.path.dirname(os.path.dirname(
        __file__)), 'resources', 'fonts', 'LiberationSerif-Regular.ttf')
    bold_font_path = os.path.join(os.path.dirname(os.path.dirname(
        __file__)), 'resources', 'fonts', 'LiberationSerif-Bold.ttf')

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

    # Upload to GCS
    try:
        blob.upload_from_string(file_data, content_type="image/png")
        return public_url
    except Exception as e:
        raise Exception(f"Error uploading to GCS: {e}") from e


async def generate_markdown_preview(
    markdown_text: str,
    refresh: bool = False,
) -> str:
    return await asyncio.to_thread(
        _generate_markdown_preview_sync,
        markdown_text,
        refresh,
    )


__all__ = [
    "DEFAULT_RESULTS",
    "MAX_AUTHORS_AND_ORGS",
    "MAX_DISTANCE",
    # "MAX_L2_DISTANCE",
    "MAX_RERANK_INPUT_LEN",
    "MIN_RERANK_INPUT_LEN",
    "MAX_RESULTS",
    "MAX_SCORE",
    "MAX_SUBQUERY_COUNT",
    "RERANK_FACTOR",
    "SCORING_YEAR_RANGE",
    "download_resource",
    "generate_markdown_preview",
    "get_public_base_url",
    "get_rerank_input_limit",
    "hybrid_bm25_component_sql",
    "hybrid_linear_recency_score_sql",
    "hybrid_semantic_score_sql",
    "hybrid_vector_component",
    "hybrid_vector_component_sql",
    "hybrid_weighted_fusion_sql",
    "is_valid_uuid",
    "normalize_identifier",
    "pack_max_score",
    "pack_resp_for_agent",
    "parse_identifier",
    "parse_request",
    "perform_bm25_search",
    "perform_embedding_search",
    "query_cache_async",
    "template_get_query_cache",
    "template_upsert_query_cache",
    "unaccent",
    "upsert_cache_async",
    "url_exists",
]
