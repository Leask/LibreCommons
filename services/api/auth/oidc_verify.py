# oidc_verify.py
import asyncio
import time
from typing import Any, Dict, Optional

import httpx
import jwt
from jwt import InvalidTokenError, PyJWTError


class OIDCConfigError(RuntimeError):
    pass


_DISCOVERY_CACHE: dict[str, tuple[float, Dict[str, Any]]] = {}
_JWKS_CACHE: dict[str, tuple[float, Dict[str, Any]]] = {}
_DISCOVERY_CACHE_TTL_SECONDS = 300
_JWKS_CACHE_TTL_SECONDS = 300
_discovery_lock = asyncio.Lock()
_jwks_lock = asyncio.Lock()


async def fetch_discovery(issuer: str) -> Dict[str, Any]:
    issuer = issuer.rstrip('/')
    url = f'{issuer}/.well-known/openid-configuration'
    now = time.time()
    cached = _DISCOVERY_CACHE.get(url)
    if cached and now - cached[0] < _DISCOVERY_CACHE_TTL_SECONDS:
        return cached[1]

    async with _discovery_lock:
        cached = _DISCOVERY_CACHE.get(url)
        now = time.time()
        if cached and now - cached[0] < _DISCOVERY_CACHE_TTL_SECONDS:
            return cached[1]

        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(url)
        if response.status_code != 200:
            raise OIDCConfigError(
                'Discovery fetch failed: '
                f'HTTP {response.status_code} - {response.text}'
            )
        data = response.json()
        _DISCOVERY_CACHE[url] = (now, data)
        return data


async def _fetch_jwks(jwks_uri: str) -> Dict[str, Any]:
    now = time.time()
    cached = _JWKS_CACHE.get(jwks_uri)
    if cached and now - cached[0] < _JWKS_CACHE_TTL_SECONDS:
        return cached[1]

    async with _jwks_lock:
        cached = _JWKS_CACHE.get(jwks_uri)
        now = time.time()
        if cached and now - cached[0] < _JWKS_CACHE_TTL_SECONDS:
            return cached[1]

        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                jwks_uri,
                headers={
                    'User-Agent': 'ii-commons-oauth2/1.0',
                    'Accept': 'application/json',
                },
            )
        if response.status_code != 200:
            raise OIDCConfigError(
                f'JWKS fetch failed: HTTP {response.status_code} - '
                f'{response.text}'
            )
        data = response.json()
        _JWKS_CACHE[jwks_uri] = (now, data)
        return data


async def _get_signing_key_from_jwt(
    jwks_uri: str,
    id_token: str,
) -> Any:
    jwks = await _fetch_jwks(jwks_uri)
    keys = jwks.get('keys') or []
    if not isinstance(keys, list) or not keys:
        raise OIDCConfigError('JWKS payload does not contain any keys')

    header = jwt.get_unverified_header(id_token)
    kid = header.get('kid')
    alg = header.get('alg')

    candidates = keys
    if kid is not None:
        matched = [key for key in keys if key.get('kid') == kid]
        if matched:
            candidates = matched

    for key in candidates:
        try:
            return jwt.PyJWK.from_dict(key, algorithm=alg).key
        except Exception:
            continue

    raise OIDCConfigError('No matching signing key found in JWKS')


async def verify_id_token_pyjwt(
    id_token: str,
    issuer: str,
    audience: str,
    expected_nonce: Optional[str] = None,
    leeway: int = 60,
) -> Dict[str, Any]:
    cfg = await fetch_discovery(issuer)
    jwks_uri = cfg.get('jwks_uri')
    if not jwks_uri:
        raise OIDCConfigError('jwks_uri missing in discovery document')

    signing_key = await _get_signing_key_from_jwt(jwks_uri, id_token)

    try:
        claims = jwt.decode(
            id_token,
            signing_key,
            algorithms=cfg.get(
                'id_token_signing_alg_values_supported',
                ['RS256'],
            ),
            audience=audience,
            issuer=issuer,
            leeway=leeway,
            options={
                'require': ['exp', 'iat', 'aud', 'iss', 'sub'],
            },
        )
    except (InvalidTokenError, PyJWTError) as exc:
        raise RuntimeError(f'ID token verification failed: {exc}') from exc

    if expected_nonce is not None:
        tok_nonce = claims.get('nonce')
        if not tok_nonce or tok_nonce != expected_nonce:
            raise RuntimeError('Invalid nonce')

    return claims


def verify_at_hash_if_present(
    claims: Dict[str, Any],
    access_token: Optional[str],
    alg: str = 'RS256',
) -> None:
    at_hash = claims.get('at_hash')
    if not at_hash or not access_token:
        return

    import base64
    import hashlib

    hash_fn = {
        'RS256': 'sha256',
        'ES256': 'sha256',
        'PS256': 'sha256',
    }.get(alg, 'sha256')
    digest = getattr(hashlib, hash_fn)(access_token.encode('ascii')).digest()
    left_half = digest[: len(digest) // 2]
    calc = base64.urlsafe_b64encode(left_half).rstrip(b'=').decode('ascii')
    if calc != at_hash:
        raise RuntimeError('at_hash mismatch')
