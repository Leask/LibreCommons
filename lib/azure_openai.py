import os

from typing import Optional
from urllib.parse import parse_qs, urlparse

from openai import AsyncAzureOpenAI

try:
    from api.auth.llm import current_llm_api_key
except ImportError:  # pragma: no cover - script-mode fallback
    from auth.llm import current_llm_api_key


_RAW_AZURE_OPENAI_ENDPOINT = (
    os.getenv('AZURE_OPENAI_ENDPOINT')
    or os.getenv('AZURE_OPENAI_AZURE_ENDPOINT')
    or ''
).strip()


def _extract_api_version(raw_endpoint: str) -> Optional[str]:
    if not raw_endpoint:
        return None
    parsed = urlparse(raw_endpoint)
    values = parse_qs(parsed.query).get('api-version') or []
    if not values:
        return None
    return values[0].strip() or None


def _normalize_azure_endpoint(raw_endpoint: str) -> str:
    if not raw_endpoint:
        return ''
    parsed = urlparse(raw_endpoint)
    if parsed.scheme and parsed.netloc:
        return f'{parsed.scheme}://{parsed.netloc}/'
    return raw_endpoint


AZURE_OPENAI_API_VERSION = os.getenv(
    'AZURE_OPENAI_API_VERSION',
    _extract_api_version(_RAW_AZURE_OPENAI_ENDPOINT)
    or '2025-04-01-preview',
)
AZURE_OPENAI_ENDPOINT = _normalize_azure_endpoint(_RAW_AZURE_OPENAI_ENDPOINT)
AZURE_OPENAI_DEPLOYMENT = os.getenv(
    'AZURE_OPENAI_DEPLOYMENT',
    os.getenv('MODEL_LLM', 'gpt-5.4-ii-agent'),
)
AZURE_OPENAI_REFINE_DEPLOYMENT = os.getenv(
    'AZURE_OPENAI_REFINE_DEPLOYMENT',
    AZURE_OPENAI_DEPLOYMENT,
)
AZURE_OPENAI_WEB_SEARCH_DEPLOYMENT = os.getenv(
    'AZURE_OPENAI_WEB_SEARCH_DEPLOYMENT',
    AZURE_OPENAI_DEPLOYMENT,
)

_default_client: Optional[AsyncAzureOpenAI] = None


def resolve_azure_api_key(explicit_token: Optional[str] = None) -> str:
    if explicit_token:
        return explicit_token

    active_token = current_llm_api_key.get()
    if active_token:
        return active_token

    for env_name in ('AZURE_OPENAI_API_KEY', 'OPENAI_API_KEY'):
        token = os.getenv(env_name)
        if isinstance(token, str) and token.strip():
            return token.strip()

    raise RuntimeError(
        'AZURE_OPENAI_API_KEY environment variable is not set and '
        'no request token was provided.'
    )


def get_azure_client(
    explicit_token: Optional[str] = None,
) -> AsyncAzureOpenAI:
    global _default_client

    endpoint = AZURE_OPENAI_ENDPOINT
    if not endpoint:
        raise RuntimeError(
            'AZURE_OPENAI_ENDPOINT environment variable is not set.'
        )

    normalized_token = explicit_token.strip() if explicit_token else None
    if normalized_token:
        return AsyncAzureOpenAI(
            api_version=AZURE_OPENAI_API_VERSION,
            azure_endpoint=endpoint,
            api_key=normalized_token,
            max_retries=0,
        )

    active_token = current_llm_api_key.get()
    if active_token:
        return AsyncAzureOpenAI(
            api_version=AZURE_OPENAI_API_VERSION,
            azure_endpoint=endpoint,
            api_key=active_token,
            max_retries=0,
        )

    if _default_client is None:
        _default_client = AsyncAzureOpenAI(
            api_version=AZURE_OPENAI_API_VERSION,
            azure_endpoint=endpoint,
            api_key=resolve_azure_api_key(None),
            max_retries=0,
        )

    return _default_client


__all__ = [
    'AZURE_OPENAI_API_VERSION',
    'AZURE_OPENAI_DEPLOYMENT',
    'AZURE_OPENAI_ENDPOINT',
    'AZURE_OPENAI_REFINE_DEPLOYMENT',
    'AZURE_OPENAI_WEB_SEARCH_DEPLOYMENT',
    'get_azure_client',
    'resolve_azure_api_key',
]
