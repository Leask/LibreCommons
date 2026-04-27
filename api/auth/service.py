"""Authentication bootstrap for the API server."""

from __future__ import annotations

import asyncio
import os
import secrets
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, Optional, Set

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
from .llm import current_llm_api_key, extract_llm_bypass_token

SESSION_DATA_KEY = 'auth'
SESSION_STATE_KEY = 'oauth_state'
SESSION_CODE_VERIFIER_KEY = 'code_verifier'
SESSION_AUTH_LEVEL_KEY = 'auth_level'
SESSION_SESSION_ID_KEY = 'session_id'
SESSION_CREATED_AT_KEY = 'created_at'
SESSION_LAST_SEEN_AT_KEY = 'last_seen_at'
SESSION_VERSION_KEY = 'session_version'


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
    session_cookie_name: str
    session_cookie_same_site: str
    session_cookie_secure: bool
    session_cookie_max_age_seconds: Optional[int]
    session_version: str
    anonymous_session_ttl_seconds: int
    anonymous_session_idle_timeout_seconds: int

    @classmethod
    def from_env(cls) -> 'AuthSettings':
        guard_disabled = os.getenv(
            'AUTH_GUARD_DISABLED', 'false').lower() == 'true'

        client_id = os.getenv('CLIENT_ID', '').strip()
        if not client_id:
            if not guard_disabled:
                raise RuntimeError(
                    'CLIENT_ID environment variable is required for OAuth setup.'
                )
            client_id = 'auth-disabled'

        redirect_uri = os.getenv(
            'REDIRECT_URI',
            'http://localhost:8081/api/auth/callback',
        ).strip()

        auth_base = os.getenv(
            'AUTH_BASE',
            'https://auth-alpha.ii.inc/hydra',
        ).rstrip('/')
        auth_url = os.getenv(
            'AUTH_URL',
            f'{auth_base}/oauth2/auth',
        ).strip() or f'{auth_base}/oauth2/auth'
        token_url = os.getenv(
            'TOKEN_URL',
            f'{auth_base}/oauth2/token',
        ).strip() or f'{auth_base}/oauth2/token'

        issuer = os.getenv('ISSUER', auth_base).rstrip('/')
        userinfo_url = os.getenv('USERINFO_URL')
        if userinfo_url:
            userinfo_url = userinfo_url.strip()

        scope = os.getenv(
            'AUTH_SCOPE',
            'openid offline profile email',
        ).strip()

        session_secret = os.getenv('SESSION_SECRET')
        if not session_secret:
            session_secret = secrets.token_urlsafe(32)

        refresh_leeway = int(os.getenv('AUTH_TOKEN_REFRESH_LEEWAY', '60'))
        api_key_prefix_len = int(os.getenv('API_KEY_PREFIX_LEN', '8'))
        session_cookie_name = (
            os.getenv('SESSION_COOKIE_NAME', 'session').strip() or 'session'
        )
        session_cookie_same_site = os.getenv(
            'SESSION_COOKIE_SAMESITE',
            'lax',
        ).strip().lower()
        if session_cookie_same_site not in {'lax', 'strict', 'none'}:
            session_cookie_same_site = 'lax'
        session_cookie_secure = (
            os.getenv('SESSION_COOKIE_SECURE', 'false')
            .strip()
            .lower()
            == 'true'
        )
        max_age_raw = os.getenv('SESSION_COOKIE_MAX_AGE_SECONDS', '').strip()
        session_cookie_max_age_seconds = int(max_age_raw) if max_age_raw else None
        session_version = os.getenv('SESSION_VERSION', '1').strip() or '1'
        anonymous_session_ttl_seconds = int(
            os.getenv('ANON_SESSION_TTL_SECONDS', str(24 * 60 * 60))
        )
        anonymous_session_idle_timeout_seconds = int(
            os.getenv('ANON_SESSION_IDLE_TIMEOUT_SECONDS', str(60 * 60))
        )
        if anonymous_session_ttl_seconds < 0:
            anonymous_session_ttl_seconds = 0
        if anonymous_session_idle_timeout_seconds < 0:
            anonymous_session_idle_timeout_seconds = 0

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
            session_cookie_name=session_cookie_name,
            session_cookie_same_site=session_cookie_same_site,
            session_cookie_secure=session_cookie_secure,
            session_cookie_max_age_seconds=session_cookie_max_age_seconds,
            session_version=session_version,
            anonymous_session_ttl_seconds=anonymous_session_ttl_seconds,
            anonymous_session_idle_timeout_seconds=anonymous_session_idle_timeout_seconds,
        )


class AuthLevel(str, Enum):
    """Enumerates the recognized authentication levels for session payloads."""

    ANONYMOUS = 'anonymous'
    AUTHENTICATED = 'authenticated'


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

    def _generate_session_id(self) -> str:
        """Create a random, URL-safe session identifier."""
        return secrets.token_urlsafe(18)

    def _prepare_authenticated_payload(
        self,
        request: Request,
        payload: Dict[str, Any],
    ) -> str:
        """Ensure authenticated sessions include metadata and persist the payload."""
        session_id = payload.get(SESSION_SESSION_ID_KEY)
        if not isinstance(session_id, str) or not session_id:
            session_id = self._generate_session_id()
        payload[SESSION_SESSION_ID_KEY] = session_id
        payload[SESSION_AUTH_LEVEL_KEY] = AuthLevel.AUTHENTICATED.value
        payload[SESSION_VERSION_KEY] = self.settings.session_version
        payload.pop(SESSION_CREATED_AT_KEY, None)
        payload.pop(SESSION_LAST_SEEN_AT_KEY, None)
        request.session[SESSION_DATA_KEY] = payload
        return session_id

    def _issue_anonymous_session(self, request: Request) -> Dict[str, Any]:
        """Create and persist a fresh anonymous session payload."""
        session_id = self._generate_session_id()
        now = int(time.time())
        payload = {
            SESSION_SESSION_ID_KEY: session_id,
            SESSION_AUTH_LEVEL_KEY: AuthLevel.ANONYMOUS.value,
            SESSION_CREATED_AT_KEY: now,
            SESSION_LAST_SEEN_AT_KEY: now,
            SESSION_VERSION_KEY: self.settings.session_version,
        }
        request.session[SESSION_DATA_KEY] = payload
        return {
            'auth_level': AuthLevel.ANONYMOUS.value,
            'session_id': session_id,
            'via': 'anonymous_session',
        }

    def _issue_transient_anonymous_identity(self) -> Dict[str, Any]:
        """Return an anonymous identity without requiring session middleware."""
        return {
            'auth_level': AuthLevel.ANONYMOUS.value,
            'session_id': None,
            'via': 'anonymous',
        }

    def _touch_anonymous_session(
        self,
        request: Request,
        payload: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Refresh the anonymous session metadata if still valid."""
        now = int(time.time())
        version = payload.get(SESSION_VERSION_KEY)
        if (
            isinstance(version, str)
            and version
            and version != self.settings.session_version
        ):
            return None

        session_id = payload.get(SESSION_SESSION_ID_KEY)
        if not isinstance(session_id, str) or not session_id:
            session_id = self._generate_session_id()

        created_at_raw = payload.get(SESSION_CREATED_AT_KEY)
        last_seen_raw = payload.get(SESSION_LAST_SEEN_AT_KEY)
        try:
            created_at = int(created_at_raw)
        except (TypeError, ValueError):
            created_at = now
        try:
            last_seen_at = int(last_seen_raw)
        except (TypeError, ValueError):
            last_seen_at = created_at

        ttl = self.settings.anonymous_session_ttl_seconds
        if ttl and ttl > 0 and now - created_at >= ttl:
            return None
        idle = self.settings.anonymous_session_idle_timeout_seconds
        if idle and idle > 0 and now - last_seen_at >= idle:
            return None

        payload[SESSION_SESSION_ID_KEY] = session_id
        payload[SESSION_AUTH_LEVEL_KEY] = AuthLevel.ANONYMOUS.value
        payload[SESSION_CREATED_AT_KEY] = created_at
        payload[SESSION_LAST_SEEN_AT_KEY] = now
        payload[SESSION_VERSION_KEY] = self.settings.session_version
        request.session[SESSION_DATA_KEY] = payload
        return {
            'auth_level': AuthLevel.ANONYMOUS.value,
            'session_id': session_id,
            'via': 'anonymous_session',
        }

    @staticmethod
    def _normalize_auth_level(payload: Dict[str, Any]) -> Optional[AuthLevel]:
        """Infer the auth level for the given session payload."""
        value = payload.get(SESSION_AUTH_LEVEL_KEY)
        if isinstance(value, str):
            try:
                return AuthLevel(value)
            except ValueError:
                pass

        user_block = payload.get('user')
        if isinstance(user_block, dict) and user_block.get('sub'):
            return AuthLevel.AUTHENTICATED

        if payload:
            return AuthLevel.ANONYMOUS
        return None

    def _resolve_session_identity(
        self,
        request: Request,
        payload: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Return the caller identity from the current session, if any."""
        level = self._normalize_auth_level(payload)
        if level is AuthLevel.AUTHENTICATED:
            user = payload.get('user') or {}
            sub = user.get('sub')
            if not sub:
                return None
            session_id = self._prepare_authenticated_payload(request, payload)
            return {
                'sub': sub,
                'email': user.get('email'),
                'via': 'session',
                'auth_level': AuthLevel.AUTHENTICATED.value,
                'session_id': session_id,
            }
        if level is AuthLevel.ANONYMOUS:
            return self._touch_anonymous_session(request, payload)
        return None

    def install(self, app: FastAPI) -> None:
        self._ensure_session_middleware(app)
        app.include_router(self.router)

    async def refresh_tokens_if_needed(
        self,
        request: Request,
        *,
        force: bool = False,
    ) -> Dict[str, Any]:
        data = self._get_auth_payload(request)
        if data is None:
            raise HTTPException(status_code=401, detail='Not logged in')

        tokens = data.get('tokens') or {}
        refresh_token = tokens.get('refresh_token')
        expires_at = tokens.get('expires_at')

        now = int(time.time())
        if (
            not force
            and expires_at
            and expires_at - self.settings.refresh_leeway_seconds > now
        ):
            return tokens

        if not refresh_token:
            self._clear_auth_payload(request)
            raise HTTPException(
                status_code=401,
                detail='Session expired; refresh token missing',
            )

        try:
            refreshed = await self.oauth_client.refresh_token(refresh_token)
        except HTTPStatusError as exc:
            self._clear_auth_payload(request)
            raise HTTPException(
                status_code=401,
                detail='Failed to refresh access token',
            ) from exc

        tokens.update(
            {
                'access_token': refreshed.get('access_token'),
                'refresh_token': refreshed.get(
                    'refresh_token',
                    refresh_token,
                ),
                'token_type': refreshed.get(
                    'token_type',
                    tokens.get('token_type'),
                ),
                'scope': refreshed.get('scope', tokens.get('scope')),
                'expires_in': refreshed.get('expires_in'),
                'expires_at': int(time.time()) + int(
                    refreshed.get('expires_in', 0)
                ),
            }
        )
        data['tokens'] = tokens
        self._prepare_authenticated_payload(request, data)
        return tokens

    def _register_routes(self) -> None:
        router = self.router

        @router.get('/api/auth/login')
        async def login(request: Request) -> RedirectResponse:
            state = self.oauth_client.make_state()
            code_verifier, code_challenge = self.oauth_client.make_pkce_pair()

            request.session[SESSION_STATE_KEY] = state
            request.session[SESSION_CODE_VERIFIER_KEY] = code_verifier

            params = QueryParams(
                {
                    'client_id': self.settings.client_id,
                    'response_type': 'code',
                    'redirect_uri': self.settings.redirect_uri,
                    'scope': self.settings.scope,
                    'state': state,
                    'code_challenge': code_challenge,
                    'code_challenge_method': 'S256',
                }
            )
            return RedirectResponse(
                url=f'{self.settings.auth_url}?{params}',
                status_code=302,
            )

        @router.get('/api/auth/me')
        async def me(request: Request) -> JSONResponse:
            user = self._require_user(request)
            return JSONResponse(
                {
                    'status': 'ok',
                    'user': {
                        'sub': user.get('sub'),
                        'email': user.get('email'),
                    },
                }
            )

        @router.post('/api/auth/logout')
        async def logout(request: Request) -> JSONResponse:
            self._clear_auth_payload(request)
            return JSONResponse({'status': 'ok'})

        @router.get('/api/auth/callback')
        async def callback(
            request: Request,
            code: Optional[str] = None,
            state: Optional[str] = None,
            error: Optional[str] = None,
        ) -> JSONResponse:
            if error:
                raise HTTPException(
                    status_code=400,
                    detail=f'OAuth error: {error}',
                )
            if not code or not state:
                raise HTTPException(
                    status_code=400,
                    detail='Missing code or state',
                )

            expected_state = request.session.get(SESSION_STATE_KEY)
            if (
                not expected_state
                or state != expected_state
                or not self.oauth_client.verify_state(state)
            ):
                raise HTTPException(status_code=400, detail='Invalid state')

            code_verifier = request.session.get(SESSION_CODE_VERIFIER_KEY)

            try:
                try:
                    token_set = await self.oauth_client.exchange_code_for_token(
                        code,
                        code_verifier=code_verifier,
                    )
                except HTTPStatusError as exc:
                    raise HTTPException(
                        status_code=exc.response.status_code,
                        detail='Token exchange failed',
                    ) from exc

                access_token = token_set.get('access_token')
                id_token = token_set.get('id_token')
                refresh_token = token_set.get('refresh_token')
                expires_in = int(token_set.get('expires_in', 0))

                if not access_token or not id_token:
                    raise HTTPException(
                        status_code=502,
                        detail='Token response missing required fields',
                    )

                try:
                    claims = await verify_id_token_pyjwt(
                        id_token=id_token,
                        issuer=self.settings.issuer,
                        audience=self.settings.client_id,
                        expected_nonce=None,
                        leeway=60,
                    )
                    verify_at_hash_if_present(
                        claims,
                        access_token,
                        alg='RS256',
                    )
                except Exception as exc:  # noqa: BLE001
                    raise HTTPException(
                        status_code=401,
                        detail=f'ID token verification failed: {exc}',
                    )

                try:
                    userinfo = await self.oauth_client.fetch_userinfo(
                        access_token
                    )
                except HTTPStatusError as exc:
                    raise HTTPException(
                        status_code=exc.response.status_code,
                        detail='userinfo request failed',
                    ) from exc

                user_sub = userinfo.get('sub') or claims.get('sub')
                user_email = userinfo.get('email') or claims.get('email')
                if not user_sub:
                    raise HTTPException(
                        status_code=502,
                        detail="userinfo payload missing 'sub'",
                    )

                expires_at = int(time.time()) + expires_in
                session_payload = {
                    'tokens': {
                        'access_token': access_token,
                        'refresh_token': refresh_token,
                        'token_type': token_set.get('token_type'),
                        'scope': token_set.get('scope'),
                        'expires_in': expires_in,
                        'expires_at': expires_at,
                    },
                    'user': {
                        'sub': user_sub,
                        'email': user_email,
                        'claims': claims,
                        'userinfo': userinfo,
                    },
                }
                previous_payload = self._get_auth_payload(request) or {}
                if isinstance(previous_payload, dict):
                    existing_session_id = previous_payload.get(
                        SESSION_SESSION_ID_KEY
                    )
                    if (
                        isinstance(existing_session_id, str)
                        and existing_session_id
                    ):
                        session_payload[SESSION_SESSION_ID_KEY] = (
                            existing_session_id
                        )
                self._prepare_authenticated_payload(request, session_payload)

                response_payload = {
                    'status': 'ok',
                    'user': {
                        'sub': user_sub,
                        'email': user_email,
                    },
                    'expires_at': expires_at,
                }

                return JSONResponse(response_payload)
            finally:
                request.session.pop(SESSION_STATE_KEY, None)
                request.session.pop(SESSION_CODE_VERIFIER_KEY, None)

        @router.post('/api/auth/api-keys')
        async def create_api_key(request: Request) -> JSONResponse:
            user = self._require_user(request)
            result = await create_api_key_for_user(
                user['sub'],
                prefix_len=self.settings.api_key_prefix_len,
            )
            return JSONResponse(
                {
                    'status': 'ok',
                    'api_key': result['api_key'],
                    'record': result['record'],
                }
            )

        @router.get('/api/auth/api-keys')
        async def list_api_keys(request: Request) -> JSONResponse:
            user = self._require_user(request)
            data = await list_api_keys_for_user(user['sub'])
            return JSONResponse({'status': 'ok', **data})

        @router.delete('/api/auth/api-keys/{key_id}')
        async def delete_api_key(
            key_id: str,
            request: Request,
        ) -> JSONResponse:
            user = self._require_user(request)
            record = await revoke_api_key_for_user(user['sub'], key_id)
            if not record:
                raise HTTPException(
                    status_code=404,
                    detail='API key not found',
                )
            return JSONResponse({'status': 'ok', 'record': record})

        @router.post('/api/auth/refresh')
        async def refresh(request: Request) -> JSONResponse:
            tokens = await self.refresh_tokens_if_needed(request, force=True)
            return JSONResponse(
                {
                    'status': 'ok',
                    'access_token': tokens.get('access_token'),
                    'expires_at': tokens.get('expires_at'),
                }
            )

    def auth_dependency(
        self,
        allowed_via: Optional[Set[str]] = None,
    ) -> Callable[..., Any]:
        allowed_normalized = (
            {value.lower() for value in allowed_via}
            if allowed_via
            else None
        )

        def _ensure_allowed(identity: Dict[str, Any]) -> Dict[str, Any]:
            if allowed_normalized is not None:
                via = str(identity.get('via', '')).lower()
                if via not in allowed_normalized:
                    raise HTTPException(
                        status_code=401,
                        detail=(
                            'Authentication method is not permitted '
                            'for this endpoint'
                        ),
                    )
            return identity

        async def dependency(
            request: Request,
            authorization: Optional[str] = Header(default=None),
        ) -> Dict[str, Any]:
            if self.settings.guard_disabled:
                return _ensure_allowed(
                    {
                        'sub': 'dev-user',
                        'email': None,
                        'via': 'disabled',
                        'auth_level': AuthLevel.AUTHENTICATED.value,
                        'session_id': None,
                    }
                )

            token = self._extract_bearer_token(authorization)

            bypass_token: Optional[str] = None
            if (
                allowed_normalized is None
                or 'llm_api_key' in allowed_normalized
            ):
                bypass_token = (
                    request.headers.get('AZURE_OPENAI_API_KEY')
                    or request.headers.get('azure_openai_api_key')
                    or request.headers.get('OPENAI_API_KEY')
                    or request.headers.get('openai_api_key')
                )
                if not bypass_token:
                    state = request.scope.get('state')
                    if isinstance(state, dict):
                        bypass_token = state.get('llm_api_key_bypass')
                if not bypass_token:
                    bypass_token = current_llm_api_key.get()
                if bypass_token:
                    return _ensure_allowed(
                        {
                            'sub': '__llm__',
                            'email': None,
                            'via': 'llm_api_key',
                            'llm_api_key': bypass_token,
                            'auth_level': AuthLevel.AUTHENTICATED.value,
                            'session_id': None,
                        }
                    )

            if token and (
                allowed_normalized is None or 'api_key' in allowed_normalized
            ):
                record = await verify_api_key_token(token)
                if record:
                    return _ensure_allowed(
                        {
                            'sub': record.user_sub,
                            'email': None,
                            'api_key_id': record.id,
                            'key_prefix': record.key_prefix,
                            'via': 'api_key',
                            'auth_level': AuthLevel.AUTHENTICATED.value,
                            'session_id': None,
                        }
                    )
                raise HTTPException(
                    status_code=401,
                    detail='Invalid or revoked API key',
                )

            if (
                token
                and allowed_normalized is not None
                and 'api_key' not in allowed_normalized
            ):
                raise HTTPException(
                    status_code=401,
                    detail=(
                        'Authentication method is not permitted '
                        'for this endpoint'
                    ),
                )

            if (
                allowed_normalized is None
                or {'session', 'anonymous_session'} & allowed_normalized
            ):
                data = self._get_auth_payload(request)
                if data:
                    identity = self._resolve_session_identity(request, data)
                    if identity:
                        return _ensure_allowed(identity)
                    self._clear_auth_payload(request)

            if allowed_normalized is None:
                return _ensure_allowed(self._issue_anonymous_session(request))

            if 'anonymous' in allowed_normalized:
                return _ensure_allowed(
                    self._issue_transient_anonymous_identity()
                )

            if 'anonymous_session' in allowed_normalized:
                return _ensure_allowed(self._issue_anonymous_session(request))

            raise HTTPException(
                status_code=401,
                detail='Authentication method is not permitted for this endpoint',
            )

        return dependency

    def api_key_dependency(self) -> Callable[..., Any]:
        async def dependency(
            authorization: Optional[str] = Header(default=None),
        ) -> Dict[str, Any]:
            if self.settings.guard_disabled:
                return {
                    'sub': 'dev-user',
                    'email': None,
                    'auth_level': AuthLevel.AUTHENTICATED.value,
                }

            token = self._extract_bearer_token(authorization)
            bypass_token = extract_llm_bypass_token(token)
            if bypass_token:
                return {
                    'sub': '__llm__',
                    'email': None,
                    'via': 'llm_api_key',
                    'llm_api_key': bypass_token,
                    'auth_level': AuthLevel.AUTHENTICATED.value,
                }
            bypass_token = current_llm_api_key.get()
            if bypass_token:
                return {
                    'sub': '__llm__',
                    'email': None,
                    'via': 'llm_api_key',
                    'llm_api_key': bypass_token,
                    'auth_level': AuthLevel.AUTHENTICATED.value,
                }
            if not token:
                raise HTTPException(
                    status_code=401,
                    detail='Missing Bearer token',
                )

            record = await verify_api_key_token(token)
            if not record:
                raise HTTPException(
                    status_code=401,
                    detail='Invalid or revoked API key',
                )

            return {
                'sub': record.user_sub,
                'email': None,
                'api_key_id': record.id,
                'key_prefix': record.key_prefix,
                'auth_level': AuthLevel.AUTHENTICATED.value,
            }

        return dependency

    @staticmethod
    def _extract_bearer_token(header_value: Optional[str]) -> Optional[str]:
        if not header_value:
            return None
        scheme, _, token = header_value.partition(' ')
        if scheme.lower() != 'bearer' or not token:
            return None
        return token.strip()

    def _require_user(self, request: Request) -> Dict[str, Any]:
        data = self._get_auth_payload(request)
        if data:
            user = data.get('user') or {}
            sub = user.get('sub')
            if sub:
                self._prepare_authenticated_payload(request, data)
                return user
        if self.settings.guard_disabled:
            return {'sub': 'dev-user', 'email': None}
        raise HTTPException(status_code=401, detail='Not logged in')

    def _ensure_session_middleware(self, app: FastAPI) -> None:
        for middleware in app.user_middleware:
            if middleware.cls is SessionMiddleware:
                return
        kwargs: Dict[str, Any] = {
            'secret_key': self.settings.session_secret,
            'same_site': self.settings.session_cookie_same_site,
            'session_cookie': self.settings.session_cookie_name,
            'https_only': self.settings.session_cookie_secure,
        }
        if self.settings.session_cookie_max_age_seconds is not None:
            kwargs['max_age'] = self.settings.session_cookie_max_age_seconds
        app.add_middleware(SessionMiddleware, **kwargs)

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


__all__ = [
    'AuthLevel',
    'AuthManager',
    'AuthSettings',
    'SESSION_DATA_KEY',
    'setup_auth',
]
