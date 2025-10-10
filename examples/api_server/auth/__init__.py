"""Authentication bootstrap for the API server."""

from __future__ import annotations

import os
import asyncio
import secrets
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Callable

from fastapi import APIRouter, FastAPI, HTTPException, Request, Header
from fastapi.responses import JSONResponse, RedirectResponse
from httpx import HTTPStatusError, QueryParams
from starlette.middleware.sessions import SessionMiddleware

from .oauth_client import OAuthClient, OAuthEndpoints
from .oidc_verify import verify_id_token_pyjwt, verify_at_hash_if_present
from .api_keys import (
    create_api_key_for_user,
    list_api_keys_for_user,
    revoke_api_key_for_user,
    verify_api_key_token,
)
from .gemini import current_gemini_token, extract_gemini_bypass_token

SESSION_DATA_KEY = "auth"
SESSION_STATE_KEY = "oauth_state"
SESSION_CODE_VERIFIER_KEY = "code_verifier"


@dataclass
class AuthSettings:
    """Typed view of authentication-related configuration."""

    client_id: str
    redirect_uri: str
    scope: str
    auth_url: str
    token_url: str
    issuer: str
    userinfo_url: Optional[str]
    session_secret: str
    refresh_leeway_seconds: int
    api_key_prefix_len: int
    guard_disabled: bool

    @classmethod
    def from_env(cls) -> "AuthSettings":
        guard_disabled = os.getenv(
            "AUTH_GUARD_DISABLED", "false").lower() == "true"

        client_id = os.getenv("CLIENT_ID", "").strip()
        if not client_id:
            if not guard_disabled:
                raise RuntimeError(
                    "CLIENT_ID environment variable is required for OAuth setup.")
            client_id = "auth-disabled"

        redirect_uri = os.getenv(
            "REDIRECT_URI", "http://localhost:8080/api/auth/callback").strip()

        auth_base = os.getenv(
            "AUTH_BASE", "https://auth-alpha.ii.inc/hydra").rstrip("/")
        auth_url = os.getenv(
            "AUTH_URL", f"{auth_base}/oauth2/auth").strip() or f"{auth_base}/oauth2/auth"
        token_url = os.getenv(
            "TOKEN_URL", f"{auth_base}/oauth2/token").strip() or f"{auth_base}/oauth2/token"

        issuer = os.getenv("ISSUER", auth_base).rstrip("/")
        userinfo_url = os.getenv("USERINFO_URL")
        if userinfo_url:
            userinfo_url = userinfo_url.strip()

        scope = os.getenv("AUTH_SCOPE", "openid offline profile email").strip()

        session_secret = os.getenv("SESSION_SECRET")
        if not session_secret:
            session_secret = secrets.token_urlsafe(32)

        refresh_leeway = int(os.getenv("AUTH_TOKEN_REFRESH_LEEWAY", "60"))
        api_key_prefix_len = int(os.getenv("API_KEY_PREFIX_LEN", "8"))

        return cls(
            client_id=client_id,
            redirect_uri=redirect_uri,
            scope=scope,
            auth_url=auth_url,
            token_url=token_url,
            issuer=issuer,
            userinfo_url=userinfo_url,
            session_secret=session_secret,
            refresh_leeway_seconds=refresh_leeway,
            api_key_prefix_len=api_key_prefix_len,
            guard_disabled=guard_disabled,
        )


class AuthManager:
    """Owns the FastAPI wiring for OAuth endpoints and session helpers."""

    def __init__(self, settings: AuthSettings) -> None:
        self.settings = settings
        endpoints = OAuthEndpoints(
            auth_url=settings.auth_url,
            token_url=settings.token_url,
            userinfo_url=settings.userinfo_url,
            issuer=settings.issuer,
        )
        self.oauth_client = OAuthClient(
            client_id=settings.client_id,
            redirect_uri=settings.redirect_uri,
            scope=settings.scope,
            endpoints=endpoints,
            session_secret=settings.session_secret,
        )
        self.router = APIRouter()
        self._register_routes()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def install(self, app: FastAPI) -> None:
        self._ensure_session_middleware(app)
        app.include_router(self.router)

    async def refresh_tokens_if_needed(self, request: Request, *, force: bool = False) -> Dict[str, Any]:
        data = self._get_auth_payload(request)
        if data is None:
            raise HTTPException(status_code=401, detail="Not logged in")

        tokens = data.get("tokens") or {}
        refresh_token = tokens.get("refresh_token")
        expires_at = tokens.get("expires_at")

        now = int(time.time())
        if not force and expires_at and expires_at - self.settings.refresh_leeway_seconds > now:
            return tokens

        if not refresh_token:
            self._clear_auth_payload(request)
            raise HTTPException(
                status_code=401, detail="Session expired; refresh token missing")

        try:
            refreshed = await self.oauth_client.refresh_token(refresh_token)
        except HTTPStatusError as exc:
            self._clear_auth_payload(request)
            raise HTTPException(
                status_code=401, detail="Failed to refresh access token") from exc

        tokens.update(
            {
                "access_token": refreshed.get("access_token"),
                "refresh_token": refreshed.get("refresh_token", refresh_token),
                "token_type": refreshed.get("token_type", tokens.get("token_type")),
                "scope": refreshed.get("scope", tokens.get("scope")),
                "expires_in": refreshed.get("expires_in"),
                "expires_at": int(time.time()) + int(refreshed.get("expires_in", 0)),
            }
        )
        data["tokens"] = tokens
        request.session[SESSION_DATA_KEY] = data
        return tokens

    # ------------------------------------------------------------------
    # Route registration
    # ------------------------------------------------------------------
    def _register_routes(self) -> None:
        router = self.router

        @router.get("/auth/login")
        async def login(request: Request) -> RedirectResponse:
            state = self.oauth_client.make_state()
            code_verifier, code_challenge = self.oauth_client.make_pkce_pair()

            request.session[SESSION_STATE_KEY] = state
            request.session[SESSION_CODE_VERIFIER_KEY] = code_verifier

            params = QueryParams(
                {
                    "client_id": self.settings.client_id,
                    "response_type": "code",
                    "redirect_uri": self.settings.redirect_uri,
                    "scope": self.settings.scope,
                    "state": state,
                    "code_challenge": code_challenge,
                    "code_challenge_method": "S256",
                }
            )
            return RedirectResponse(url=f"{self.settings.auth_url}?{params}", status_code=302)

        @router.get("/auth/me")
        async def me(request: Request) -> JSONResponse:
            user = self._require_user(request)
            return JSONResponse(
                {
                    "status": "ok",
                    "user": {
                        "sub": user.get("sub"),
                        "email": user.get("email"),
                    },
                }
            )

        @router.post("/auth/logout")
        async def logout(request: Request) -> JSONResponse:
            self._clear_auth_payload(request)
            return JSONResponse({"status": "ok"})

        @router.get("/auth/callback")
        async def callback(request: Request, code: Optional[str] = None, state: Optional[str] = None, error: Optional[str] = None) -> JSONResponse:
            if error:
                raise HTTPException(
                    status_code=400, detail=f"OAuth error: {error}")
            if not code or not state:
                raise HTTPException(
                    status_code=400, detail="Missing code or state")

            expected_state = request.session.get(SESSION_STATE_KEY)
            if not expected_state or state != expected_state or not self.oauth_client.verify_state(state):
                raise HTTPException(status_code=400, detail="Invalid state")

            code_verifier = request.session.get(SESSION_CODE_VERIFIER_KEY)

            try:
                try:
                    token_set = await self.oauth_client.exchange_code_for_token(code, code_verifier=code_verifier)
                except HTTPStatusError as exc:
                    raise HTTPException(
                        status_code=exc.response.status_code, detail="Token exchange failed") from exc

                access_token = token_set.get("access_token")
                id_token = token_set.get("id_token")
                refresh_token = token_set.get("refresh_token")
                expires_in = int(token_set.get("expires_in", 0))

                if not access_token or not id_token:
                    raise HTTPException(
                        status_code=502, detail="Token response missing required fields")

                try:
                    claims = verify_id_token_pyjwt(
                        id_token=id_token,
                        issuer=self.settings.issuer,
                        audience=self.settings.client_id,
                        expected_nonce=None,
                        leeway=60,
                    )
                    verify_at_hash_if_present(
                        claims, access_token, alg="RS256")
                except Exception as exc:  # noqa: BLE001
                    raise HTTPException(
                        status_code=401, detail=f"ID token verification failed: {exc}")

                try:
                    userinfo = await self.oauth_client.fetch_userinfo(access_token)
                except HTTPStatusError as exc:
                    raise HTTPException(
                        status_code=exc.response.status_code, detail="userinfo request failed") from exc

                user_sub = userinfo.get("sub") or claims.get("sub")
                user_email = userinfo.get("email") or claims.get("email")
                if not user_sub:
                    raise HTTPException(
                        status_code=502, detail="userinfo payload missing 'sub'")

                expires_at = int(time.time()) + expires_in
                session_payload = {
                    "tokens": {
                        "access_token": access_token,
                        "refresh_token": refresh_token,
                        "token_type": token_set.get("token_type"),
                        "scope": token_set.get("scope"),
                        "expires_in": expires_in,
                        "expires_at": expires_at,
                    },
                    "user": {
                        "sub": user_sub,
                        "email": user_email,
                        "claims": claims,
                        "userinfo": userinfo,
                    },
                }
                request.session[SESSION_DATA_KEY] = session_payload

                response_payload = {
                    "status": "ok",
                    "user": {
                        "sub": user_sub,
                        "email": user_email,
                    },
                    "expires_at": expires_at,
                }

                return JSONResponse(response_payload)
            finally:
                request.session.pop(SESSION_STATE_KEY, None)
                request.session.pop(SESSION_CODE_VERIFIER_KEY, None)

        @router.post("/auth/api-keys")
        async def create_api_key(request: Request) -> JSONResponse:
            user = self._require_user(request)
            result = await create_api_key_for_user(
                user["sub"], prefix_len=self.settings.api_key_prefix_len
            )
            return JSONResponse({
                "status": "ok",
                "api_key": result["api_key"],
                "record": result["record"],
            })

        @router.get("/auth/api-keys")
        async def list_api_keys(request: Request) -> JSONResponse:
            user = self._require_user(request)
            data = await list_api_keys_for_user(user["sub"])
            return JSONResponse({
                "status": "ok",
                **data,
            })

        @router.delete("/auth/api-keys/{key_id}")
        async def delete_api_key(key_id: str, request: Request) -> JSONResponse:
            user = self._require_user(request)
            record = await revoke_api_key_for_user(user["sub"], key_id)
            if not record:
                raise HTTPException(
                    status_code=404, detail="API key not found")
            return JSONResponse({
                "status": "ok",
                "record": record,
            })

        @router.post("/auth/refresh")
        async def refresh(request: Request) -> JSONResponse:
            tokens = await self.refresh_tokens_if_needed(request, force=True)
            return JSONResponse(
                {
                    "status": "ok",
                    "access_token": tokens.get("access_token"),
                    "expires_at": tokens.get("expires_at"),
                }
            )

    def auth_dependency(self) -> Callable[..., Any]:
        async def dependency(request: Request, authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
            if self.settings.guard_disabled:
                return {"sub": "dev-user", "via": "disabled"}

            token = self._extract_bearer_token(authorization)
            bypass_token = extract_gemini_bypass_token(token)
            if not bypass_token:
                state = request.scope.get("state")
                if isinstance(state, dict):
                    bypass_token = state.get("gemini_token_bypass")
            if not bypass_token:
                bypass_token = current_gemini_token.get()
            if bypass_token:
                return {
                    "sub": "__gemini__",
                    "via": "gemini_token",
                    "gemini_token": bypass_token,
                }
            record = None
            if token:
                record = await asyncio.to_thread(verify_api_key_token, token)
                if record:
                    return {"sub": record.user_sub, "api_key_id": record.id, "key_prefix": record.key_prefix, "via": "api_key"}

            data = self._get_auth_payload(request)
            if data:
                user = data.get("user") or {}
                sub = user.get("sub")
                if sub:
                    return {"sub": sub, "email": user.get("email"), "via": "session"}

            if token:
                raise HTTPException(
                    status_code=401, detail="Invalid or revoked API key")
            raise HTTPException(status_code=401, detail="Not logged in")

        return dependency

    def api_key_dependency(self) -> Callable[..., Any]:
        async def dependency(authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
            if self.settings.guard_disabled:
                return {"sub": "dev-user", "email": None}

            token = self._extract_bearer_token(authorization)
            bypass_token = extract_gemini_bypass_token(token)
            if bypass_token:
                return {
                    "sub": "__gemini__",
                    "email": None,
                    "via": "gemini_token",
                    "gemini_token": bypass_token,
                }
            bypass_token = current_gemini_token.get()
            if bypass_token:
                return {
                    "sub": "__gemini__",
                    "email": None,
                    "via": "gemini_token",
                    "gemini_token": bypass_token,
                }
            if not token:
                raise HTTPException(
                    status_code=401, detail="Missing Bearer token")

            record = await asyncio.to_thread(verify_api_key_token, token)
            if not record:
                raise HTTPException(
                    status_code=401, detail="Invalid or revoked API key")

            return {"sub": record.user_sub, "api_key_id": record.id, "key_prefix": record.key_prefix}

        return dependency

    @staticmethod
    def _extract_bearer_token(header_value: Optional[str]) -> Optional[str]:
        if not header_value:
            return None
        scheme, _, token = header_value.partition(' ')
        if scheme.lower() != 'bearer' or not token:
            return None
        return token.strip()

    # ------------------------------------------------------------------
    def _require_user(self, request: Request) -> Dict[str, Any]:
        data = self._get_auth_payload(request)
        if data:
            user = data.get("user") or {}
            sub = user.get("sub")
            if sub:
                return user
        if self.settings.guard_disabled:
            return {"sub": "dev-user", "email": None}
        raise HTTPException(status_code=401, detail="Not logged in")

    # Session helpers
    # ------------------------------------------------------------------
    def _ensure_session_middleware(self, app: FastAPI) -> None:
        for middleware in app.user_middleware:
            if middleware.cls is SessionMiddleware:
                return
        app.add_middleware(
            SessionMiddleware, secret_key=self.settings.session_secret, same_site="lax")

    def _get_auth_payload(self, request: Request) -> Optional[Dict[str, Any]]:
        payload = request.session.get(SESSION_DATA_KEY)
        if isinstance(payload, dict):
            return payload
        return None

    def _clear_auth_payload(self, request: Request) -> None:
        request.session.pop(SESSION_DATA_KEY, None)
        request.session.pop(SESSION_STATE_KEY, None)
        request.session.pop(SESSION_CODE_VERIFIER_KEY, None)


def setup_auth(app: FastAPI) -> AuthManager:
    settings = AuthSettings.from_env()
    manager = AuthManager(settings)
    manager.install(app)
    return manager


__all__ = ["AuthManager", "AuthSettings", "SESSION_DATA_KEY", "setup_auth"]
