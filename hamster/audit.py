from __future__ import annotations

import asyncio
import json
from typing import Any

from lib.db import execute_query, table_name
from lib.sql import (
    build_hamster_run_storage_statements,
    build_insert_hamster_run_sql,
)

from .reporting import summarize_operations


HAMSTER_RUNS_TABLE = table_name('sys_hamster_runs')
_storage_ready = False
_storage_lock = asyncio.Lock()


async def ensure_hamster_run_storage() -> None:
    global _storage_ready
    if _storage_ready:
        return

    async with _storage_lock:
        if _storage_ready:
            return
        for statement in build_hamster_run_storage_statements(
            table_name=HAMSTER_RUNS_TABLE,
        ):
            await execute_query(statement, access_mode='primary')
        _storage_ready = True


async def record_hamster_cycle_result(
    worker: object,
    result: dict[str, Any],
) -> None:
    await ensure_hamster_run_storage()
    worker_name = worker.__class__.__name__
    dataset = (
        result.get('dataset')
        or getattr(worker, 'dataset_name', None)
        or 'unknown'
    )
    stats = result.get('stats') or {}
    operations = summarize_operations(result.get('operations') or []) or {}
    await execute_query(
        build_insert_hamster_run_sql(table_name=HAMSTER_RUNS_TABLE),
        (
            worker_name,
            str(dataset),
            bool(result.get('active', True)),
            json.dumps(stats, ensure_ascii=False),
            json.dumps(operations, ensure_ascii=False),
        ),
        access_mode='primary',
    )


__all__ = [
    'HAMSTER_RUNS_TABLE',
    'ensure_hamster_run_storage',
    'record_hamster_cycle_result',
]
