from __future__ import annotations

import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


DEFAULT_API_ROOT = 'https://commons.ii.inc'


def api_root() -> str:
    return os.getenv('II_COMMONS_API_ROOT', DEFAULT_API_ROOT).rstrip('/')


def request_json(
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
) -> Any:
    data = None
    headers = {
        'Accept': 'application/json',
        'User-Agent': 'ii-commons-cli/0.1.0',
    }
    if payload is not None:
        data = json.dumps(payload).encode('utf-8')
        headers['Content-Type'] = 'application/json'

    api_key = os.getenv('II_COMMONS_API_KEY')
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'

    request = Request(
        f'{api_root()}{path}',
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urlopen(request, timeout=120) as response:
            return json.loads(response.read().decode('utf-8'))
    except HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')
        raise SystemExit(f'HTTP {exc.code}: {detail}') from exc
    except URLError as exc:
        raise SystemExit(f'Request failed: {exc.reason}') from exc


def get_meta(identifier: str) -> Any:
    return request_json('GET', f'/api/meta/{quote(identifier, safe="")}')


def get_markdown(identifier: str) -> Any:
    return request_json('GET', f'/api/markdown/json/{quote(identifier, safe="")}')


def get_cutoff() -> Any:
    return request_json('GET', '/api/knowledge/cutoff')

