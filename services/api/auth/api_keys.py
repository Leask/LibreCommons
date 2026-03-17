"""API key generation and persistence utilities."""

from __future__ import annotations

import asyncio
import secrets
import string
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Iterable, Optional

import bcrypt

try:
    from ..lib.db import execute_query_async
except ImportError:  # pragma: no cover - script-mode fallback
    from lib.db import execute_query_async

_PREFIX_ALPHABET = string.ascii_lowercase + string.digits
_SECRET_BYTES = 32


@dataclass
class ApiKeyRecord:
    id: str
    user_sub: str
    key_prefix: str
    key_hash: str
    created_at: datetime
    last_used_at: Optional[datetime]
    revoked_at: Optional[datetime]

    def to_safe_dict(self) -> Dict[str, Any]:
        return {
            'id': self.id,
            'key_prefix': self.key_prefix,
            'created_at': self.created_at.isoformat(),
            'last_used_at': self.last_used_at.isoformat() if self.last_used_at else None,
            'revoked_at': self.revoked_at.isoformat() if self.revoked_at else None,
        }


def _generate_prefix(length: int) -> str:
    return ''.join(secrets.choice(_PREFIX_ALPHABET) for _ in range(length))


async def _hash_secret(secret: str) -> str:
    return await asyncio.to_thread(
        lambda: bcrypt.hashpw(
            secret.encode('utf-8'),
            bcrypt.gensalt(),
        ).decode('utf-8')
    )


async def _insert_api_key(
    user_sub: str,
    key_prefix: str,
    key_hash: str,
) -> ApiKeyRecord:
    rows = await execute_query_async(
        """
        INSERT INTO api_keys (user_sub, key_prefix, key_hash)
        VALUES (%s, %s, %s)
        RETURNING id::text, user_sub, key_prefix, key_hash, created_at, last_used_at, revoked_at
        """,
        (user_sub, key_prefix, key_hash),
    )
    if not rows:
        raise RuntimeError('Failed to insert API key record')
    return ApiKeyRecord(**rows[0])


async def _list_api_keys(user_sub: str) -> Iterable[ApiKeyRecord]:
    rows = await execute_query_async(
        """
        SELECT id::text, user_sub, key_prefix, key_hash, created_at, last_used_at, revoked_at
        FROM api_keys
        WHERE user_sub = %s
        ORDER BY created_at DESC
        """,
        (user_sub,),
    )
    return [ApiKeyRecord(**row) for row in rows]


async def _revoke_api_key(user_sub: str, key_id: str) -> Optional[ApiKeyRecord]:
    rows = await execute_query_async(
        """
        UPDATE api_keys
        SET revoked_at = now()
        WHERE id = %s AND user_sub = %s AND revoked_at IS NULL
        RETURNING id::text, user_sub, key_prefix, key_hash, created_at, last_used_at, revoked_at
        """,
        (key_id, user_sub),
    )
    if not rows:
        return None
    return ApiKeyRecord(**rows[0])


async def _get_active_api_key(prefix: str) -> Optional[ApiKeyRecord]:
    rows = await execute_query_async(
        """
        SELECT id::text, user_sub, key_prefix, key_hash, created_at, last_used_at, revoked_at
        FROM api_keys
        WHERE key_prefix = %s AND revoked_at IS NULL
        LIMIT 1
        """,
        (prefix,),
    )
    if not rows:
        return None
    return ApiKeyRecord(**rows[0])


async def _touch_last_used(key_id: str) -> None:
    await execute_query_async(
        """
        UPDATE api_keys
        SET last_used_at = now()
        WHERE id = %s
        """,
        (key_id,),
    )


async def verify_api_key_token(token: str) -> Optional[ApiKeyRecord]:
    prefix, sep, secret = token.partition('.')
    if not prefix or not secret or sep != '.':
        return None

    record = await _get_active_api_key(prefix)
    if not record:
        return None

    is_valid = await asyncio.to_thread(
        bcrypt.checkpw,
        secret.encode('utf-8'),
        record.key_hash.encode('utf-8'),
    )
    if not is_valid:
        return None

    await _touch_last_used(record.id)
    return record


async def create_api_key_for_user(
    user_sub: str,
    *,
    prefix_len: int = 8,
) -> Dict[str, Any]:
    prefix = _generate_prefix(prefix_len)
    secret = secrets.token_urlsafe(_SECRET_BYTES)
    key_hash = await _hash_secret(secret)
    record = await _insert_api_key(user_sub, prefix, key_hash)
    return {
        'api_key': f'{prefix}.{secret}',
        'record': record.to_safe_dict(),
    }


async def list_api_keys_for_user(user_sub: str) -> Dict[str, Any]:
    records = [
        record.to_safe_dict()
        for record in await _list_api_keys(user_sub)
        if record.revoked_at is None
    ]
    return {'keys': records}


async def revoke_api_key_for_user(
    user_sub: str,
    key_id: str,
) -> Optional[Dict[str, Any]]:
    record = await _revoke_api_key(user_sub, key_id)
    return record.to_safe_dict() if record else None


__all__ = [
    'create_api_key_for_user',
    'list_api_keys_for_user',
    'revoke_api_key_for_user',
    'verify_api_key_token',
]
