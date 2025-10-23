"""Utilities for bypassing auth via the gemini_token query parameter."""

from __future__ import annotations

import os
from contextvars import ContextVar
from typing import Iterable, Sequence, Set
from urllib.parse import parse_qs

from starlette.types import ASGIApp, Receive, Scope, Send


BYPASS_QUERY_PARAM = "gemini_token"
BYPASS_HEADER_PREFIX = "gemini::"
DEFAULT_ALLOWED_METHODS: Set[str] = {"POST"}
DEFAULT_ALLOWED_PATH_PREFIXES: Set[str] = {
    '/',
    '/messages',
    '/api/messages',
    '/arxiv/query',
    '/pubmed/query',
    '/api/arxiv/query',
    '/api/pubmed/query',
}


current_gemini_token: ContextVar[str | None] = ContextVar(
    "current_gemini_token",
    default=None,
)


def _normalize_path(path: str | None) -> str:
    if not path or path == "/":
        return "/"
    normalized = path.rstrip("/")
    return normalized or "/"


def _load_path_prefixes(default: Set[str], overrides: Sequence[str] | None) -> Set[str]:
    if overrides:
        return {(_normalize_path(p) if p else "/") for p in overrides}
    return set(default)


def _split_env_list(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def extract_gemini_bypass_token(token: str | None, *, prefix: str = BYPASS_HEADER_PREFIX) -> str | None:
    if not token:
        return None
    if not token.startswith(prefix):
        return None
    payload = token[len(prefix):]
    return payload or None


class GeminiTokenBypassMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        query_param: str = BYPASS_QUERY_PARAM,
        header_prefix: str = BYPASS_HEADER_PREFIX,
        allowed_path_prefixes: Sequence[str] | None = None,
        allowed_methods: Iterable[str] | None = None,
        env_override: str | None = None,
    ) -> None:
        self.app = app
        self.query_param = query_param
        self.header_prefix = header_prefix
        env_paths = _split_env_list(
            os.getenv(env_override, "") if env_override else None)
        combined_paths: list[str] | None
        if allowed_path_prefixes:
            combined_paths = list(allowed_path_prefixes)
            combined_paths.extend(env_paths)
        else:
            combined_paths = env_paths if env_paths else None
        self.allowed_path_prefixes = _load_path_prefixes(
            DEFAULT_ALLOWED_PATH_PREFIXES,
            combined_paths,
        )
        self.allowed_methods = (
            {method.upper() for method in allowed_methods}
            if allowed_methods is not None
            else set(DEFAULT_ALLOWED_METHODS)
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "").upper()
        path = _normalize_path(scope.get("path"))
        token = None

        if not self.allowed_methods or method in self.allowed_methods:
            if any(
                path == prefix or path.startswith(prefix + "/")
                for prefix in self.allowed_path_prefixes
            ):
                raw_qs = scope.get("query_string", b"")
                if raw_qs:
                    try:
                        query_params = parse_qs(
                            raw_qs.decode("utf-8", errors="ignore"),
                            keep_blank_values=True,
                        )
                    except Exception:
                        query_params = {}

                    token_candidates = query_params.get(self.query_param)
                    if token_candidates:
                        token = next(
                            (value for value in reversed(
                                token_candidates) if value),
                            None,
                        )

        scope_state = scope.setdefault("state", {})
        token_context = None

        if token:
            scope_state["gemini_token_bypass"] = token
            header_value = f"Bearer {self.header_prefix}{token}".encode(
                "latin-1")
            headers = list(scope.get("headers", []))
            if not any(key.lower() == b"authorization" for key, _ in headers):
                headers.append((b"authorization", header_value))
                scope["headers"] = headers
            token_context = current_gemini_token.set(token)

        try:
            await self.app(scope, receive, send)
        finally:
            if token_context is not None:
                current_gemini_token.reset(token_context)


__all__ = [
    "BYPASS_HEADER_PREFIX",
    "BYPASS_QUERY_PARAM",
    "GeminiTokenBypassMiddleware",
    "extract_gemini_bypass_token",
    "current_gemini_token",
]
