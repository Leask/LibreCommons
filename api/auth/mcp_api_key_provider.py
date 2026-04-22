from __future__ import annotations

import asyncio
from typing import Optional

from fastmcp.server.auth.auth import AccessToken, TokenVerifier

from .api_keys import verify_api_key_token
from .llm import extract_llm_bypass_token


class MCPAPIKeyAuthProvider(TokenVerifier):
    """FastMCP auth provider that verifies II Commons API keys."""

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        required_scopes: Optional[list[str]] = None,
        guard_disabled: bool = False,
    ) -> None:
        super().__init__(base_url=base_url, required_scopes=required_scopes)
        self._guard_disabled = guard_disabled

    async def verify_token(self, token: str) -> AccessToken | None:
        if self._guard_disabled:
            # Development mode bypass.
            return AccessToken(
                token=token or "dev-mcp-token",
                client_id="dev-mcp-client",
                scopes=[],
                claims={"sub": "dev-user", "via": "disabled"},
            )

        if not token:
            return None

        bypass_token = extract_llm_bypass_token(token)
        if bypass_token:
            return AccessToken(
                token=token,
                client_id='llm-api-key',
                scopes=[],
                claims={
                    'sub': '__llm__',
                    'via': 'llm_api_key',
                    'llm_api_key': bypass_token,
                },
            )

        record = await verify_api_key_token(token)
        if record is None:
            return None

        return AccessToken(
            token=token,
            client_id=record.key_prefix,
            scopes=[],
            claims={
                "sub": record.user_sub,
                "api_key_id": record.id,
                "key_prefix": record.key_prefix,
            },
        )


__all__ = ["MCPAPIKeyAuthProvider"]
