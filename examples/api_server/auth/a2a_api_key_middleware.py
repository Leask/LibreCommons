"""Starlette middleware enforcing Bearer API key auth for A2A RPC endpoints."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import SESSION_DATA_KEY
from .api_keys import verify_api_key_token
from .usage import UsageLimitExceeded, record_a2a_usage

logger = logging.getLogger(__name__)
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



        gemini_header_token = request.headers.get("GEMINI_API_KEY")
        if gemini_header_token:
            request.state.auth_via = "gemini_api_key"
            request.state.gemini_token = gemini_header_token.strip() or None
            return await call_next(request)

        token = self._extract_bearer_token(request.headers.get("authorization-ii"))
        if token:
            record = await asyncio.to_thread(verify_api_key_token, token)
            if record is None:
                return self._unauthorized("Invalid or revoked API key")

            user_sub = record.user_sub
            try:
                await record_a2a_usage(user_sub, message_count=1)
            except UsageLimitExceeded as exc:
                return self._quota_exceeded(str(exc))

            record = await asyncio.to_thread(verify_api_key_token, token)
            if record is None:
                return self._unauthorized("Invalid or revoked API key")

            request.state.api_key = record
            request.state.auth_via = "api_key"
            request.state.user_sub = user_sub
            return await call_next(request)

        #bypass_token = extract_gemini_bypass_token(token)
        #if bypass_token:
        #    request.state.gemini_token = bypass_token
        #    request.state.auth_via = "gemini_token"
        #    return await call_next(request)

        user = self._get_session_user(request)
        if user is not None:
            user_sub = user.get("sub")
            if not user_sub:
                return self._unauthorized("Invalid session payload")
            try:
                await record_a2a_usage(user_sub, message_count=1)
            except UsageLimitExceeded as exc:
                return self._quota_exceeded(str(exc))

            request.state.session_user = user
            request.state.auth_via = "session"
            request.state.user_sub = user_sub
            return await call_next(request)

        return self._unauthorized("Missing Bearer token or session")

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

    @staticmethod
    def _quota_exceeded(message: str) -> JSONResponse:
        return JSONResponse(
            {"detail": message},
            status_code=429,
        )

    def _get_session_user(self, request: Request) -> Optional[Dict[str, Any]]:
        try:
            session = request.session
        except (RuntimeError, AssertionError):
            logger.exception("Failed to read session data for path %s", request.url.path)
            return None

        payload = session.get(SESSION_DATA_KEY)
        if not isinstance(payload, dict):
            return None

        user = payload.get("user")
        if isinstance(user, dict) and user.get("sub"):
            return user
        return None


__all__ = ["A2ABearerAuthMiddleware"]
