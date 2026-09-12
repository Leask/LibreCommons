"""Starlette middleware enforcing auth and owner isolation for A2A RPC."""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, Optional

from fastapi import HTTPException
from starlette.authentication import AuthCredentials, BaseUser
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from .api_keys import verify_api_key_token
from .llm import extract_llm_bypass_token
from .service import SESSION_DATA_KEY, AuthLevel, AuthManager
from .usage import UsageLimitExceeded, record_a2a_usage

logger = logging.getLogger(__name__)


class A2AOwnerUser(BaseUser):
    """Expose a stable task owner to the A2A SDK call context."""

    def __init__(self, owner: str, *, authenticated: bool) -> None:
        self._owner = owner
        self._authenticated = authenticated

    @property
    def is_authenticated(self) -> bool:
        return self._authenticated

    @property
    def display_name(self) -> str:
        return self._owner

    @property
    def identity(self) -> str:
        return self._owner


class A2ABearerAuthMiddleware(BaseHTTPMiddleware):
    """Authenticate A2A RPC requests and bind a stable task owner."""

    def __init__(
        self,
        app,
        *,
        rpc_path: str = '/',
        guard_disabled: bool = False,
        auth_manager: Optional[AuthManager] = None,
    ) -> None:
        super().__init__(app)
        normalized = rpc_path.rstrip('/') or '/'
        self._rpc_path = normalized
        self._guard_disabled = guard_disabled
        self._auth_manager = auth_manager
        self._auth_dependency = (
            auth_manager.auth_dependency() if auth_manager else None
        )

    async def dispatch(self, request: Request, call_next):
        if request.method != 'POST':
            return await call_next(request)

        if not self._is_protected_path(request.url.path):
            return await call_next(request)

        if self._guard_disabled:
            self._bind_owner(
                request,
                owner='dev:disabled',
                authenticated=True,
            )
            return await call_next(request)

        llm_header_token = (
            request.headers.get('AZURE_OPENAI_API_KEY')
            or request.headers.get('OPENAI_API_KEY')
        )
        if llm_header_token and llm_header_token.strip():
            self._set_llm_identity(request, llm_header_token.strip())
            return await call_next(request)

        authorization = request.headers.get('authorization')
        token = self._extract_bearer_token(authorization)
        llm_bypass_token = extract_llm_bypass_token(token)
        if llm_bypass_token:
            self._set_llm_identity(request, llm_bypass_token)
            return await call_next(request)

        if token:
            record = await verify_api_key_token(token)
            if record is None:
                return self._unauthorized('Invalid or revoked API key')

            user_sub = record.user_sub
            try:
                await record_a2a_usage(user_sub, message_count=1)
            except UsageLimitExceeded as exc:
                return self._quota_exceeded(str(exc))

            request.state.api_key = record
            request.state.auth_via = 'api_key'
            request.state.user_sub = user_sub
            request.state.auth_identity = {
                'sub': record.user_sub,
                'email': None,
                'api_key_id': record.id,
                'key_prefix': record.key_prefix,
                'via': 'api_key',
                'auth_level': AuthLevel.AUTHENTICATED.value,
                'session_id': None,
            }
            self._bind_owner(
                request,
                owner=f'sub:{user_sub}',
                authenticated=True,
            )
            return await call_next(request)

        if self._auth_dependency is not None:
            try:
                identity = await self._auth_dependency(
                    request,
                    authorization,
                )
            except HTTPException as exc:
                detail = exc.detail or 'Not authorized'
                if exc.status_code == 401:
                    return self._unauthorized(detail)
                if exc.status_code == 429:
                    return self._quota_exceeded(detail)
                return JSONResponse(
                    {'detail': detail},
                    status_code=exc.status_code,
                )

            if (
                identity.get('auth_level')
                == AuthLevel.AUTHENTICATED.value
                and identity.get('sub')
            ):
                try:
                    await record_a2a_usage(
                        identity['sub'],
                        message_count=1,
                    )
                except UsageLimitExceeded as exc:
                    return self._quota_exceeded(str(exc))

            request.state.auth_identity = identity
            request.state.auth_via = identity.get('via')
            if identity.get('via') == 'session' and identity.get('sub'):
                request.state.session_user = {
                    'sub': identity.get('sub'),
                    'email': identity.get('email'),
                }
            if identity.get('sub'):
                request.state.user_sub = identity['sub']
            session_id = identity.get('session_id')
            if session_id:
                request.state.session_id = session_id

            owner = self._owner_from_identity(identity)
            if owner is None:
                return self._unauthorized(
                    'Authentication did not provide a stable task owner'
                )
            self._bind_owner(
                request,
                owner=owner,
                authenticated=(
                    identity.get('auth_level')
                    == AuthLevel.AUTHENTICATED.value
                ),
            )
            return await call_next(request)

        user = self._get_session_user(request)
        if user is not None:
            user_sub = user.get('sub')
            if not user_sub:
                return self._unauthorized('Invalid session payload')
            try:
                await record_a2a_usage(user_sub, message_count=1)
            except UsageLimitExceeded as exc:
                return self._quota_exceeded(str(exc))

            request.state.session_user = user
            request.state.auth_via = 'session'
            request.state.user_sub = user_sub
            self._bind_owner(
                request,
                owner=f'sub:{user_sub}',
                authenticated=True,
            )
            return await call_next(request)

        return self._unauthorized('Missing Bearer token or session')

    def _is_protected_path(self, path: str) -> bool:
        normalized = path.rstrip('/') or '/'
        return normalized == self._rpc_path

    @staticmethod
    def _extract_bearer_token(
        header_value: Optional[str],
    ) -> Optional[str]:
        if not header_value:
            return None
        scheme, _, token = header_value.partition(' ')
        if scheme.lower() != 'bearer' or not token:
            return None
        return token.strip()

    @staticmethod
    def _llm_owner(token: str) -> str:
        digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
        return f'llm:{digest}'

    @classmethod
    def _owner_from_identity(
        cls,
        identity: Dict[str, Any],
    ) -> Optional[str]:
        via = str(identity.get('via') or '').strip().lower()
        if via == 'llm_api_key':
            token = str(identity.get('llm_api_key') or '').strip()
            return cls._llm_owner(token) if token else None

        auth_level = identity.get('auth_level')
        user_sub = str(identity.get('sub') or '').strip()
        if auth_level == AuthLevel.AUTHENTICATED.value and user_sub:
            return f'sub:{user_sub}'

        session_id = str(identity.get('session_id') or '').strip()
        if session_id:
            return f'session:{session_id}'
        return None

    @classmethod
    def _set_llm_identity(cls, request: Request, token: str) -> None:
        request.state.auth_via = 'llm_api_key'
        request.state.llm_api_key = token
        cls._bind_owner(
            request,
            owner=cls._llm_owner(token),
            authenticated=True,
        )

    @staticmethod
    def _bind_owner(
        request: Request,
        *,
        owner: str,
        authenticated: bool,
    ) -> None:
        scopes = ['authenticated'] if authenticated else []
        request.scope['auth'] = AuthCredentials(scopes)
        request.scope['user'] = A2AOwnerUser(
            owner,
            authenticated=authenticated,
        )
        request.state.a2a_owner = owner

    @staticmethod
    def _unauthorized(message: str) -> JSONResponse:
        return JSONResponse(
            {'detail': message},
            status_code=401,
            headers={'WWW-Authenticate': 'Bearer'},
        )

    @staticmethod
    def _quota_exceeded(message: str) -> JSONResponse:
        return JSONResponse(
            {'detail': message},
            status_code=429,
        )

    def _get_session_user(
        self,
        request: Request,
    ) -> Optional[Dict[str, Any]]:
        try:
            session = request.session
        except (RuntimeError, AssertionError):
            logger.exception(
                'Failed to read session data for path %s',
                request.url.path,
            )
            return None

        payload = session.get(SESSION_DATA_KEY)
        if not isinstance(payload, dict):
            return None

        user = payload.get('user')
        if isinstance(user, dict) and user.get('sub'):
            return user
        return None


__all__ = ['A2ABearerAuthMiddleware', 'A2AOwnerUser']
