from types import SimpleNamespace

import pytest
from a2a.types import a2a_pb2
from a2a.utils.errors import InvalidRequestError

import api.a2a_task_store as task_store_module
from api.a2a_task_store import PostgresTaskStore


pytestmark = [pytest.mark.anyio, pytest.mark.unit]


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def _context(owner: str = 'test-owner'):
    return SimpleNamespace(
        user=SimpleNamespace(user_name=owner),
    )


def _task(
    task_id: str = 'task-1',
    context_id: str = 'context-1',
) -> a2a_pb2.Task:
    task = a2a_pb2.Task(id=task_id, context_id=context_id)
    task.status.state = a2a_pb2.TASK_STATE_COMPLETED
    task.status.timestamp.GetCurrentTime()
    return task


async def test_postgres_task_store_saves_to_primary(monkeypatch):
    calls = []

    async def fake_execute_query(sql, values, *, access_mode):
        calls.append((sql, values, access_mode))
        return []

    monkeypatch.setattr(
        task_store_module,
        'execute_query',
        fake_execute_query,
    )
    task = _task()

    await PostgresTaskStore().save(task, _context())

    assert len(calls) == 1
    sql, values, access_mode = calls[0]
    assert 'ON CONFLICT (owner, task_id)' in sql
    assert access_mode == 'primary'
    assert values[:4] == (
        'test-owner',
        'task-1',
        'context-1',
        a2a_pb2.TASK_STATE_COMPLETED,
    )
    assert a2a_pb2.Task.FromString(values[5]) == task


async def test_postgres_task_store_reads_from_primary(monkeypatch):
    task = _task()

    async def fake_execute_query(sql, values, *, access_mode):
        assert 'WHERE owner = %s AND task_id = %s' in sql
        assert values == ('test-owner', 'task-1')
        assert access_mode == 'primary'
        return [{'task_data': memoryview(task.SerializeToString())}]

    monkeypatch.setattr(
        task_store_module,
        'execute_query',
        fake_execute_query,
    )

    result = await PostgresTaskStore().get('task-1', _context())

    assert result == task


async def test_postgres_task_store_lists_tasks(monkeypatch):
    first = _task('task-2')
    second = _task('task-1')
    calls = []

    async def fake_execute_query(sql, values, *, access_mode):
        calls.append((sql, values, access_mode))
        if 'COUNT(*)' in sql:
            return [{'total_size': 2}]
        return [
            {
                'task_id': first.id,
                'task_data': first.SerializeToString(),
            },
            {
                'task_id': second.id,
                'task_data': second.SerializeToString(),
            },
        ]

    monkeypatch.setattr(
        task_store_module,
        'execute_query',
        fake_execute_query,
    )
    params = a2a_pb2.ListTasksRequest(
        context_id='context-1',
        page_size=10,
    )

    result = await PostgresTaskStore().list(params, _context())

    assert result.total_size == 2
    assert result.page_size == 10
    assert [task.id for task in result.tasks] == ['task-2', 'task-1']
    assert result.next_page_token == ''
    assert len(calls) == 2
    assert all(call[2] == 'primary' for call in calls)


async def test_postgres_task_store_deletes_from_primary(monkeypatch):
    calls = []

    async def fake_execute_query(sql, values, *, access_mode):
        calls.append((sql, values, access_mode))
        return []

    monkeypatch.setattr(
        task_store_module,
        'execute_query',
        fake_execute_query,
    )

    await PostgresTaskStore().delete('task-1', _context())

    assert len(calls) == 1
    sql, values, access_mode = calls[0]
    assert sql.startswith('DELETE FROM')
    assert values == ('test-owner', 'task-1')
    assert access_mode == 'primary'


async def test_postgres_task_store_rejects_empty_owner(monkeypatch):
    async def unexpected_execute_query(*args, **kwargs):
        raise AssertionError('database must not be called without an owner')

    monkeypatch.setattr(
        task_store_module,
        'execute_query',
        unexpected_execute_query,
    )

    with pytest.raises(
        InvalidRequestError,
        match='Task owner scope is required',
    ):
        await PostgresTaskStore().save(_task(), _context(owner=''))


async def test_same_task_id_is_scoped_by_owner(monkeypatch):
    tasks = {}

    async def fake_execute_query(sql, values, *, access_mode):
        assert access_mode == 'primary'
        if sql.startswith('INSERT INTO'):
            owner, task_id, *_, task_data = values
            tasks[(owner, task_id)] = task_data
            return []
        owner, task_id = values
        task_data = tasks.get((owner, task_id))
        return [{'task_data': task_data}] if task_data else []

    monkeypatch.setattr(
        task_store_module,
        'execute_query',
        fake_execute_query,
    )
    store = PostgresTaskStore()
    owner_a_task = _task(context_id='context-a')
    owner_b_task = _task(context_id='context-b')

    await store.save(owner_a_task, _context('owner-a'))
    await store.save(owner_b_task, _context('owner-b'))

    assert await store.get('task-1', _context('owner-a')) == owner_a_task
    assert await store.get('task-1', _context('owner-b')) == owner_b_task
