"""Reusable OAuth 2.0 / OIDC helper utilities."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

import httpx
from itsdangerous import URLSafeSerializer


@dataclass
class OAuthEndpoints:
    """Normalized OAuth / OIDC endpoint configuration."""

    auth_url: str
    token_url: str
    userinfo_url: Optional[str]
    issuer: str


class OAuthClient:
    """Encapsulates state, PKCE, and token exchange helpers."""

    def __init__(self, *, client_id: str, redirect_uri: str, scope: str, endpoints: OAuthEndpoints, session_secret: str) -> None:
        self._client_id = client_id
        self._redirect_uri = redirect_uri
        self._scope = scope
        self._endpoints = endpoints
        self._serializer = URLSafeSerializer(session_secret, salt="state-signer")

    # ------------------------------------------------------------------
    # PKCE & State helpers
    # ------------------------------------------------------------------
    def make_state(self) -> str:
        raw = secrets.token_urlsafe(32)
        return self._serializer.dumps(raw)

    def verify_state(self, signed_state: str) -> bool:
        try:
            _ = self._serializer.loads(signed_state)
            return True
        except Exception:
            return False

    @staticmethod
    def make_pkce_pair() -> Tuple[str, str]:
        code_verifier = base64.urlsafe_b64encode(os.urandom(40)).rstrip(b"=").decode("ascii")
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
        code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        return code_verifier, code_challenge

    # ------------------------------------------------------------------
    # Token & userinfo helpers
    # ------------------------------------------------------------------
    async def exchange_code_for_token(self, code: str, *, code_verifier: Optional[str]) -> Dict[str, Any]:
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._redirect_uri,
            "client_id": self._client_id,
        }
        if code_verifier:
            data["code_verifier"] = code_verifier

        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                self._endpoints.token_url,
                data=data,
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
        if resp.status_code != 200:
            raise httpx.HTTPStatusError("Token exchange failed", request=resp.request, response=resp)
        return resp.json()

    async def refresh_token(self, refresh_token: str) -> Dict[str, Any]:
        data = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "redirect_uri": self._redirect_uri,
            "client_id": self._client_id,
        }
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                self._endpoints.token_url,
                data=data,
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
        if resp.status_code != 200:
            raise httpx.HTTPStatusError("Refresh token exchange failed", request=resp.request, response=resp)
        return resp.json()

    async def fetch_userinfo(self, access_token: str) -> Dict[str, Any]:
        url = self._endpoints.userinfo_url
        if not url:
            cfg = await self._discover_oidc_document()
            url = cfg.get("userinfo_endpoint")
            if not url:
                raise RuntimeError("userinfo_endpoint missing in discovery document")

        headers = {"Authorization": f"Bearer {access_token}"}
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(url, headers=headers)
        if resp.status_code != 200:
            raise httpx.HTTPStatusError("userinfo request failed", request=resp.request, response=resp)
        return resp.json()

    # ------------------------------------------------------------------
    async def _discover_oidc_document(self) -> Dict[str, Any]:
        issuer = self._endpoints.issuer.rstrip("/")
        discovery_url = f"{issuer}/.well-known/openid-configuration"
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(discovery_url)
        if resp.status_code != 200:
            raise httpx.HTTPStatusError("OIDC discovery failed", request=resp.request, response=resp)
        return resp.json()


__all__ = ["OAuthClient", "OAuthEndpoints"]
