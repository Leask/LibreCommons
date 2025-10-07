"""API key generation and persistence utilities."""

from __future__ import annotations

import asyncio
import secrets
import string
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Iterable, Optional

import bcrypt
from psycopg.errors import UniqueViolation

from handler.db import get_pool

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
            "id": self.id,
            "key_prefix": self.key_prefix,
            "created_at": self.created_at.isoformat(),
            "last_used_at": self.last_used_at.isoformat() if self.last_used_at else None,
            "revoked_at": self.revoked_at.isoformat() if self.revoked_at else None,
        }


def _generate_prefix(length: int) -> str:
    return "".join(secrets.choice(_PREFIX_ALPHABET) for _ in range(length))


def _hash_secret(secret: str) -> str:
    return bcrypt.hashpw(secret.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _insert_api_key(user_sub: str, key_prefix: str, key_hash: str) -> ApiKeyRecord:
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    """
                    INSERT INTO api_keys (user_sub, key_prefix, key_hash)
                    VALUES (%s, %s, %s)
                    RETURNING id::text, user_sub, key_prefix, key_hash, created_at, last_used_at, revoked_at
                    """,
                    (user_sub, key_prefix, key_hash),
                )
            except UniqueViolation as exc:
                conn.rollback()
                raise exc
            row = cur.fetchone()
            return ApiKeyRecord(*row)


def _list_api_keys(user_sub: str) -> Iterable[ApiKeyRecord]:
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text, user_sub, key_prefix, key_hash, created_at, last_used_at, revoked_at
                FROM api_keys
                WHERE user_sub = %s
                ORDER BY created_at DESC
                """,
                (user_sub,),
            )
            for row in cur.fetchall():
                yield ApiKeyRecord(*row)


def _revoke_api_key(user_sub: str, key_id: str) -> Optional[ApiKeyRecord]:
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE api_keys
                SET revoked_at = now()
                WHERE id = %s AND user_sub = %s AND revoked_at IS NULL
                RETURNING id::text, user_sub, key_prefix, key_hash, created_at, last_used_at, revoked_at
                """,
                (key_id, user_sub),
            )
            row = cur.fetchone()
            if row:
                return ApiKeyRecord(*row)
            return None



def _get_active_api_key(prefix: str) -> Optional[ApiKeyRecord]:
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text, user_sub, key_prefix, key_hash, created_at, last_used_at, revoked_at
                FROM api_keys
                WHERE key_prefix = %s AND revoked_at IS NULL
                LIMIT 1
                """,
                (prefix,),
            )
            row = cur.fetchone()
            if row:
                return ApiKeyRecord(*row)
            return None


def _touch_last_used(key_id: str) -> None:
    pool = get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE api_keys
                SET last_used_at = now()
                WHERE id = %s
                """,
                (key_id,),
            )


def verify_api_key_token(token: str) -> Optional[ApiKeyRecord]:
    prefix, sep, secret = token.partition('.')
    if not prefix or not secret or sep != '.':
        return None

    record = _get_active_api_key(prefix)
    if not record:
        return None

    if not bcrypt.checkpw(secret.encode('utf-8'), record.key_hash.encode('utf-8')):
        return None

    _touch_last_used(record.id)
    return record



async def create_api_key_for_user(user_sub: str, *, prefix_len: int = 8) -> Dict[str, Any]:
    def _create() -> Dict[str, Any]:
        prefix = _generate_prefix(prefix_len)
        secret = secrets.token_urlsafe(_SECRET_BYTES)
        key_hash = _hash_secret(secret)
        record = _insert_api_key(user_sub, prefix, key_hash)
        return {
            "api_key": f"{prefix}.{secret}",
            "record": record.to_safe_dict(),
        }

    return await asyncio.to_thread(_create)


async def list_api_keys_for_user(user_sub: str) -> Dict[str, Any]:
    def _list() -> Dict[str, Any]:
        records = [
            record.to_safe_dict()
            for record in _list_api_keys(user_sub)
            if record.revoked_at is None
        ]
        return {"keys": records}

    return await asyncio.to_thread(_list)


async def revoke_api_key_for_user(user_sub: str, key_id: str) -> Optional[Dict[str, Any]]:
    def _revoke() -> Optional[Dict[str, Any]]:
        record = _revoke_api_key(user_sub, key_id)
        return record.to_safe_dict() if record else None

    return await asyncio.to_thread(_revoke)


__all__ = [
    "create_api_key_for_user",
    "list_api_keys_for_user",
    "revoke_api_key_for_user",
    "verify_api_key_token",
]
