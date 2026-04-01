from contextlib import contextmanager

from lib import psql


class FakeCursor:
    def __init__(self, conn, rows, description, statusmessage='SELECT 1'):
        self._conn = conn
        self._rows = list(rows)
        self.description = description
        self.statusmessage = statusmessage
        self.rowcount = len(self._rows)

    def fetchall(self):
        if self._conn.closed:
            raise RuntimeError('fetchall after connection closed')
        return list(self._rows)


class FakeConnection:
    def __init__(self, rows, description):
        self.closed = False
        self.autocommit = True
        self._rows = rows
        self._description = description

    def execute(self, sql, values=None):
        del sql, values
        return FakeCursor(self, self._rows, self._description)

    def commit(self):
        return None


class FakePool:
    def __init__(self, rows, description):
        self._rows = rows
        self._description = description
        self.last_connection = None

    @contextmanager
    def connection(self):
        conn = FakeConnection(self._rows, self._description)
        self.last_connection = conn
        try:
            yield conn
        finally:
            conn.closed = True


def test_query_materializes_results_inside_connection(monkeypatch):
    pool = FakePool(
        rows=[(1, 'alpha')],
        description=[('id',), ('name',)],
    )
    monkeypatch.setattr(psql, 'pool', pool)
    monkeypatch.setattr(psql, 'init_pool', lambda: pool)

    rows = psql.query('SELECT 1')

    assert rows == [{'id': 1, 'name': 'alpha'}]
    assert pool.last_connection is not None
    assert pool.last_connection.closed is True


def test_execute_returns_buffered_result_after_connection_closes(monkeypatch):
    pool = FakePool(
        rows=[(42,)],
        description=[('value',)],
    )
    monkeypatch.setattr(psql, 'pool', pool)
    monkeypatch.setattr(psql, 'init_pool', lambda: pool)

    result = psql.execute('SELECT 42')

    assert pool.last_connection is not None
    assert pool.last_connection.closed is True
    assert result.fetchone() == (42,)
    assert result.fetchone() is None


def test_init_pool_ensures_extensions_only_once(monkeypatch):
    calls = {'count': 0}

    class DummyPool:
        pass

    def fake_connection_pool(**kwargs):
        return DummyPool()

    def fake_ensure_extensions():
        calls['count'] += 1

    monkeypatch.setattr(psql, 'pool', None)
    monkeypatch.setattr(psql, '_extensions_ensured', False)
    monkeypatch.setattr(psql, 'ConnectionPool', fake_connection_pool)
    monkeypatch.setattr(psql, 'ensure_extensions', fake_ensure_extensions)

    first = psql.init_pool()
    second = psql.init_pool()

    assert first is second
    assert calls['count'] == 1
