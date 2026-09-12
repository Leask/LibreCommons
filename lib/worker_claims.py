import logging
import os

from lib.db import execute_query, query, table_name
from lib.sql import (
    build_release_worker_claim_sql,
    build_try_claim_worker_task_sql,
)


logger = logging.getLogger(__name__)

WORKER_CLAIMS_TABLE = table_name('sys_worker_claims')
DEFAULT_WORKER_CLAIM_LEASE_SECONDS = max(
    30,
    int(os.getenv('WORKER_CLAIM_LEASE_SECONDS', '300')),
)

async def try_claim_worker_task(
    *,
    task_key: str,
    task_type: str,
    worker_id: str,
    lease_seconds: int = DEFAULT_WORKER_CLAIM_LEASE_SECONDS,
) -> bool:
    rows = await query(
        build_try_claim_worker_task_sql(table_name=WORKER_CLAIMS_TABLE),
        (
            task_key,
            task_type,
            worker_id,
            int(lease_seconds),
        ),
        access_mode='primary',
    )
    return bool(rows)


async def release_worker_claim(
    *,
    task_key: str,
    worker_id: str,
) -> None:
    if not task_key:
        return
    await execute_query(
        build_release_worker_claim_sql(table_name=WORKER_CLAIMS_TABLE),
        (task_key, worker_id),
        access_mode='primary',
    )


async def release_worker_claim_safely(
    *,
    task_key: str | None,
    worker_id: str,
) -> None:
    if not task_key:
        return
    try:
        await release_worker_claim(task_key=task_key, worker_id=worker_id)
    except Exception as exc:
        logger.warning(
            'Failed to release worker claim task_key=%s worker_id=%s: %s',
            task_key,
            worker_id,
            exc,
            exc_info=True,
        )


__all__ = [
    'DEFAULT_WORKER_CLAIM_LEASE_SECONDS',
    'WORKER_CLAIMS_TABLE',
    'release_worker_claim',
    'release_worker_claim_safely',
    'try_claim_worker_task',
]
