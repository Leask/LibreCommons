import os
import re
import unicodedata
from collections.abc import Mapping

import aiohttp
import httpx

from fastapi import UploadFile
from a2a.server.agent_execution import RequestContext

# Shared constants
SELF_HOST_MODEL_SERVER_URL_BASE = os.getenv(
    "MODEL_SERVER_URL_BASE", "http://localhost:8001")
MAX_DISTANCE = 2
MAX_SCORE = 10
MAX_AUTHORS_AND_ORGS = 10

# Image table name used across handlers
IMAGE_TABLE_NAME = "is_pd12m"


async def image_encode_sig_from_file(uploaded_file: UploadFile) -> list:
    """
    Encodes an uploaded image file using the siglip2/encode_image endpoint.
    Returns a List[List[float]].
    """
    form_data = aiohttp.FormData()
    form_data.add_field(
        'files',
        await uploaded_file.read(),
        filename=uploaded_file.filename,
        content_type=uploaded_file.content_type
    )
    # Reset file pointer in case it is reused elsewhere
    await uploaded_file.seek(0)
    async with aiohttp.ClientSession() as session:
        async with session.post(f"{SELF_HOST_MODEL_SERVER_URL_BASE}/siglip2/encode_image", data=form_data) as response:
            if response.status == 200:
                return await response.json()
            print(f"Error encoding image {uploaded_file.filename}: {response.status} {await response.text()}")
    return []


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
    """Parse RequestContext into (input_text, input_data, is_streaming, session_id, gemini_token)."""
    input_text, input_data = None, None
    is_streaming = False
    session_id = None
    gemini_token = None

    # Get session ID from context_id (conversation context) or task_id
    session_id = context.context_id or context.task_id

    # Validate session_id format if present
    if session_id and not is_valid_uuid(session_id):
        raise ValueError(
            f"Invalid session_id format: {session_id}. Expected UUID format.")

    # Check if this is a streaming request by examining configuration
    config = context.configuration
    streaming_modes = ["text/stream",
                       "application/stream", "text/plain+stream"]
    is_streaming = (
        config
        and config.accepted_output_modes
        and any(mode in config.accepted_output_modes for mode in streaming_modes)
    ) or (not config.blocking if (config and config.blocking is not None) else False)

    metadata = context.metadata
    if metadata and 'streaming' in metadata:
        is_streaming = metadata.get('streaming', False)

    call_context = context.call_context
    if call_context and isinstance(getattr(call_context, "state", None), dict):
        state = call_context.state
        headers = state.get("headers") or {}

        header_token = None
        header_getter = headers.get if hasattr(headers, "get") else None

        if isinstance(headers, Mapping):
            header_token = headers.get(
                "GEMINI_API_KEY") or headers.get("gemini_api_key")
            if header_token is None:
                for key, value in headers.items():
                    if isinstance(key, str) and key.lower().replace('-', '_') == "gemini_api_key":
                        header_token = value
                        break
        elif callable(header_getter):
            header_token = header_getter(
                "GEMINI_API_KEY") or header_getter("gemini_api_key")

        if isinstance(header_token, (list, tuple)):
            header_token = header_token[0] if header_token else None

        if isinstance(header_token, str):
            header_token = header_token.strip() or None

        if header_token:
            gemini_token = header_token

    if not gemini_token:
        env_token = os.getenv("GEMINI_API_KEY")
        if isinstance(env_token, str):
            env_token = env_token.strip() or None
        gemini_token = env_token

    print(f'[USER]: streaming={is_streaming}, session_id={session_id}')
    for part in context.message.parts:
        if part.root.kind == "data":
            input_data = part.root.data
            break
        if part.root.kind == "text":
            input_text = part.root.text
            break
    return input_text, input_data, is_streaming, session_id, gemini_token


async def url_exists(url: str) -> bool:
    async with httpx.AsyncClient(follow_redirects=True, timeout=5.0) as client:
        try:
            resp = await client.head(url)
            return resp.status_code == 200
        except httpx.RequestError:
            return False


async def download(url: str, timeout: float = 30.0) -> str:
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.text


__all__ = [
    "SELF_HOST_MODEL_SERVER_URL_BASE",
    "MAX_DISTANCE",
    "MAX_AUTHORS_AND_ORGS",
    "MAX_SCORE",
    "IMAGE_TABLE_NAME",
    "image_encode_sig_from_file",
    "is_valid_uuid",
    "parse_request",
    "url_exists",
    "download",
    "unaccent",
]
