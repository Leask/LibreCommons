"""PostgreSQL-backed A2A task storage shared by all API replicas."""

from __future__ import annotations

from datetime import datetime, timezone

from a2a.server.context import ServerCallContext
from a2a.server.owner_resolver import OwnerResolver
from a2a.server.tasks import TaskStore
from a2a.types import a2a_pb2
from a2a.types.a2a_pb2 import Task
from a2a.utils.constants import DEFAULT_LIST_TASKS_PAGE_SIZE
from a2a.utils.errors import InvalidParamsError
from a2a.utils.task import decode_page_token, encode_page_token

from lib.db import execute_query, table_name
from lib.sql import (
    build_count_agent_tasks_sql,
    build_delete_agent_task_sql,
    build_get_agent_task_sql,
    build_list_agent_tasks_sql,
    build_upsert_agent_task_sql,
)


TASK_TABLE = table_name('agent_tasks')


def resolve_a2a_task_owner(context: ServerCallContext) -> str:
    """Resolve a non-empty owner or fail before touching shared task state."""
    owner = str(context.user.user_name or '').strip()
    if not owner:
        raise RuntimeError('A2A task owner scope is missing')
    return owner


def _task_timestamp(task: Task) -> datetime | None:
    if not task.HasField('status'):
        return None
    if not task.status.HasField('timestamp'):
        return None
    return task.status.timestamp.ToDatetime(tzinfo=timezone.utc)


def _task_state(task: Task) -> int | None:
    if not task.HasField('status'):
        return None
    return int(task.status.state)


def _decode_task(payload: bytes | memoryview) -> Task:
    return Task.FromString(bytes(payload))


class PostgresTaskStore(TaskStore):
    """Persist A2A tasks on the primary database for replica-safe access."""

    def __init__(
        self,
        owner_resolver: OwnerResolver = resolve_a2a_task_owner,
    ) -> None:
        self.owner_resolver = owner_resolver

    async def save(self, task: Task, context: ServerCallContext) -> None:
        owner = self.owner_resolver(context)
        await execute_query(
            build_upsert_agent_task_sql(table_name=TASK_TABLE),
            (
                owner,
                task.id,
                task.context_id,
                _task_state(task),
                _task_timestamp(task),
                task.SerializeToString(),
            ),
            access_mode='primary',
        )

    async def get(
        self,
        task_id: str,
        context: ServerCallContext,
    ) -> Task | None:
        owner = self.owner_resolver(context)
        rows = await execute_query(
            build_get_agent_task_sql(table_name=TASK_TABLE),
            (owner, task_id),
            access_mode='primary',
        )
        if not rows:
            return None
        return _decode_task(rows[0]['task_data'])

    async def list(
        self,
        params: a2a_pb2.ListTasksRequest,
        context: ServerCallContext,
    ) -> a2a_pb2.ListTasksResponse:
        owner = self.owner_resolver(context)
        status = int(params.status) if params.status else None
        timestamp_after = (
            params.status_timestamp_after.ToDatetime(tzinfo=timezone.utc)
            if params.HasField('status_timestamp_after')
            else None
        )

        count_sql, count_values = build_count_agent_tasks_sql(
            table_name=TASK_TABLE,
            owner=owner,
            context_id=params.context_id or None,
            status=status,
            timestamp_after=timestamp_after,
        )
        count_rows = await execute_query(
            count_sql,
            count_values,
            access_mode='primary',
        )
        total_size = int(count_rows[0]['total_size']) if count_rows else 0

        page_task_id = None
        page_timestamp = None
        if params.page_token:
            page_task_id = decode_page_token(params.page_token)
            page_task = await self.get(page_task_id, context)
            if page_task is None:
                raise InvalidParamsError(
                    f'Invalid page token: {params.page_token}'
                )
            page_timestamp = _task_timestamp(page_task)

        page_size = params.page_size or DEFAULT_LIST_TASKS_PAGE_SIZE
        list_sql, list_values = build_list_agent_tasks_sql(
            table_name=TASK_TABLE,
            owner=owner,
            context_id=params.context_id or None,
            status=status,
            timestamp_after=timestamp_after,
            page_task_id=page_task_id,
            page_timestamp=page_timestamp,
            limit=page_size + 1,
        )
        rows = await execute_query(
            list_sql,
            list_values,
            access_mode='primary',
        )
        next_page_token = (
            encode_page_token(str(rows[page_size]['task_id']))
            if len(rows) > page_size
            else None
        )
        tasks = [
            _decode_task(row['task_data'])
            for row in rows[:page_size]
        ]
        return a2a_pb2.ListTasksResponse(
            tasks=tasks,
            next_page_token=next_page_token,
            total_size=total_size,
            page_size=page_size,
        )

    async def delete(
        self,
        task_id: str,
        context: ServerCallContext,
    ) -> None:
        owner = self.owner_resolver(context)
        await execute_query(
            build_delete_agent_task_sql(table_name=TASK_TABLE),
            (owner, task_id),
            access_mode='primary',
        )


__all__ = ['PostgresTaskStore', 'resolve_a2a_task_owner']
