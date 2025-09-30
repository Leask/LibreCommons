"""Starlette middleware enforcing Bearer API key auth for A2A RPC endpoints."""

from __future__ import annotations

import asyncio
from typing import Optional

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from .api_keys import verify_api_key_token
from .gemini import extract_gemini_bypass_token


class A2ABearerAuthMiddleware(BaseHTTPMiddleware):
    """Require `Authorization: Bearer <api_key>` on the configured RPC route."""

    def __init__(self, app, *, rpc_path: str = "/", guard_disabled: bool = False) -> None:
        super().__init__(app)
        normalized = rpc_path.rstrip("/") or "/"
        self._rpc_path = normalized
        self._guard_disabled = guard_disabled

    async def dispatch(self, request: Request, call_next):
        if self._guard_disabled or request.method != "POST":
            return await call_next(request)

        if not self._is_protected_path(request.url.path):
            return await call_next(request)

        token = self._extract_bearer_token(request.headers.get("authorization"))
        if not token:
            return self._unauthorized("Missing Bearer token")

        bypass_token = extract_gemini_bypass_token(token)
        if bypass_token:
            request.state.gemini_token = bypass_token
            request.state.auth_via = "gemini_token"
            return await call_next(request)

        record = await asyncio.to_thread(verify_api_key_token, token)
        if record is None:
            return self._unauthorized("Invalid or revoked API key")

        request.state.api_key = record
        return await call_next(request)

    def _is_protected_path(self, path: str) -> bool:
        normalized = path.rstrip("/") or "/"
        return normalized == self._rpc_path

    @staticmethod
    def _extract_bearer_token(header_value: Optional[str]) -> Optional[str]:
        if not header_value:
            return None
        scheme, _, token = header_value.partition(" ")
        if scheme.lower() != "bearer" or not token:
            return None
        return token.strip()

    @staticmethod
    def _unauthorized(message: str) -> JSONResponse:
        return JSONResponse(
            {"detail": message},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )


__all__ = ["A2ABearerAuthMiddleware"]
