import asyncio

from datetime import datetime
from typing import Optional, Dict, Any

from lib.db import execute_query
from lib.retrieval import is_valid_uuid
from lib.schema import table_name


_session_schema_ready = False
SESSION_TABLE = table_name('agent_sessions')
HISTORY_TABLE = table_name('agent_history')
_SESSION_SCHEMA_RETRYABLE_ERROR = 'tuple concurrently updated'


class Session:
    """Session management class for handling user sessions."""

    def __init__(
        self,
        id: int = None,
        session_id: str = None,
        topic: str = None,
        token: int = 0,
        created_at: datetime = None,
        updated_at: datetime = None,
    ):
        self.id = id
        self.session_id = session_id
        self.topic = topic
        self.token = token
        self.created_at = created_at
        self.updated_at = updated_at

    def to_dict(self) -> Dict[str, Any]:
        return {
            'id': self.id,
            'session_id': self.session_id,
            'topic': self.topic,
            'token': self.token,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
        }

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> 'Session':
        return Session(
            id=data.get('id'),
            session_id=data.get('session_id'),
            topic=data.get('topic'),
            token=data.get('token', 0),
            created_at=data.get('created_at'),
            updated_at=data.get('updated_at'),
        )


class ChatHistory:
    """Chat history management class for handling conversation records."""

    def __init__(
        self,
        id: int = None,
        session_id: str = None,
        user_message: str = None,
        agent_message: str = None,
        token: int = 0,
        created_at: datetime = None,
    ):
        self.id = id
        self.session_id = session_id
        self.user_message = user_message
        self.agent_message = agent_message
        self.token = token
        self.created_at = created_at

    def to_dict(self) -> Dict[str, Any]:
        return {
            'id': self.id,
            'session_id': self.session_id,
            'user_message': self.user_message,
            'agent_message': self.agent_message,
            'token': self.token,
            'created_at': self.created_at,
        }

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> 'ChatHistory':
        return ChatHistory(
            id=data.get('id'),
            session_id=data.get('session_id'),
            user_message=data.get('user_message'),
            agent_message=data.get('agent_message'),
            token=data.get('token', 0),
            created_at=data.get('created_at'),
        )


async def create_session_async(session_id: str, topic: str) -> Session:
    if len(topic) > 140:
        raise ValueError('Topic must be 140 characters or less')

    await _ensure_session_table_async()

    sql = f"""
    INSERT INTO {SESSION_TABLE} (
        session_id,
        topic,
        token
    )
    VALUES (%s, %s, 0)
    RETURNING id, session_id, topic, token, created_at, updated_at
    """
    result = await execute_query(sql, (session_id, topic))
    if result:
        return Session.from_dict(result[0])
    raise Exception('Failed to create session')


async def update_session_async(
    session_id: str,
    topic: Optional[str] = None,
) -> Optional[Session]:
    if topic is not None and len(topic) > 140:
        raise ValueError('Topic must be 140 characters or less')

    update_fields = []
    values = []
    if topic is not None:
        update_fields.append('topic = %s')
        values.append(topic)

    if not update_fields:
        raise ValueError('At least one field must be provided for update')

    values.append(session_id)

    sql = f"""
    UPDATE {SESSION_TABLE}
    SET {', '.join(update_fields)}
    WHERE session_id = %s
    RETURNING id, session_id, topic, token, created_at, updated_at
    """
    result = await execute_query(sql, tuple(values))
    if result:
        return Session.from_dict(result[0])
    return None


async def get_session_async(session_id: str) -> Optional[Session]:
    if not is_valid_uuid(session_id):
        return None
    await _ensure_session_table_async()
    sql = f"""
    SELECT id, session_id, topic, token, created_at, updated_at
    FROM {SESSION_TABLE}
    WHERE session_id = %s
    """
    result = await execute_query(sql, (session_id,))
    if result:
        return Session.from_dict(result[0])
    return None


async def init_session_schema() -> None:
    global _session_schema_ready
    if _session_schema_ready:
        return

    await _execute_session_schema_ddl(
        'CREATE EXTENSION IF NOT EXISTS citext',
        access_mode='primary',
    )

    sessions_sql = f"""
    CREATE TABLE IF NOT EXISTS {SESSION_TABLE} (
        id BIGSERIAL PRIMARY KEY,
        session_id UUID NOT NULL UNIQUE,
        topic public.citext NOT NULL,
        token INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT agent_sessions_topic_length_check
            CHECK (char_length(topic::text) <= 140)
    )
    """
    history_sql = f"""
    CREATE TABLE IF NOT EXISTS {HISTORY_TABLE} (
        id BIGSERIAL PRIMARY KEY,
        session_id UUID NOT NULL,
        user_message TEXT NOT NULL,
        agent_message TEXT NOT NULL,
        token INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT agent_history_session_id_fkey
            FOREIGN KEY (session_id)
            REFERENCES {SESSION_TABLE} (session_id)
            ON DELETE CASCADE
    )
    """
    await _execute_session_schema_ddl(sessions_sql, access_mode='primary')
    await _execute_session_schema_ddl(history_sql, access_mode='primary')

    trigger_sqls = [
        """
        CREATE OR REPLACE FUNCTION commons.touch_agent_sessions_updated_at()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            NEW.updated_at := clock_timestamp();
            RETURN NEW;
        END;
        $$
        """.strip(),
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_trigger
                WHERE tgname = 'trig_touch_agent_sessions'
                  AND tgrelid = '{SESSION_TABLE}'::regclass
                  AND NOT tgisinternal
            ) THEN
                CREATE TRIGGER trig_touch_agent_sessions
                BEFORE UPDATE ON {SESSION_TABLE}
                FOR EACH ROW
                EXECUTE FUNCTION commons.touch_agent_sessions_updated_at();
            END IF;
        EXCEPTION
            WHEN duplicate_object THEN
                NULL;
        END;
        $$;
        """.strip(),
    ]
    for trigger_sql in trigger_sqls:
        await _execute_session_schema_ddl(trigger_sql, access_mode='primary')

    sessions_index_sqls = [
        'CREATE INDEX IF NOT EXISTS agent_sessions__session_id__idx '
        f'ON {SESSION_TABLE} (session_id)',
        'CREATE INDEX IF NOT EXISTS agent_sessions__created_at__idx '
        f'ON {SESSION_TABLE} (created_at)',
        'CREATE INDEX IF NOT EXISTS agent_sessions__updated_at__idx '
        f'ON {SESSION_TABLE} (updated_at)',
        'CREATE INDEX IF NOT EXISTS agent_sessions__topic__idx '
        f'ON {SESSION_TABLE} (topic)',
    ]
    history_index_sqls = [
        'CREATE INDEX IF NOT EXISTS agent_history__session_id__idx '
        f'ON {HISTORY_TABLE} (session_id)',
        'CREATE INDEX IF NOT EXISTS agent_history__created_at__idx '
        f'ON {HISTORY_TABLE} (created_at)',
        'CREATE INDEX IF NOT EXISTS agent_history__token__idx '
        f'ON {HISTORY_TABLE} (token)',
    ]
    for index_sql in sessions_index_sqls + history_index_sqls:
        await _execute_session_schema_ddl(index_sql, access_mode='primary')

    _session_schema_ready = True


async def _ensure_session_table_async() -> None:
    # Provision session schema during service startup instead of on request
    # paths to avoid DDL under traffic.
    return None


async def _execute_session_schema_ddl(
    sql: str,
    *,
    access_mode: str = 'primary',
    max_attempts: int = 5,
) -> None:
    for attempt in range(1, max_attempts + 1):
        try:
            await execute_query(sql, access_mode=access_mode)
            return
        except Exception as exc:
            if (
                _SESSION_SCHEMA_RETRYABLE_ERROR not in str(exc).lower()
                or attempt >= max_attempts
            ):
                raise
            await asyncio.sleep(0.1 * attempt)


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


async def update_session_tokens_async(session_id: str) -> None:
    sql = f"""
    UPDATE {SESSION_TABLE}
    SET token = (
        SELECT COALESCE(SUM(token), 0)
        FROM {HISTORY_TABLE}
        WHERE session_id = %s
    )
    WHERE session_id = %s
    """
    await execute_query(sql, (session_id, session_id))


def extract_topic_from_message(message: str) -> str:
    import re

    lines = message.split('\n')
    for line in lines:
        match = re.search(r'Change topic to:\s*(.+)', line.strip(), re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return None


async def add_chat_history_async(
    session_id: str,
    user_message: str,
    agent_message: str,
    token: int = 0,
) -> ChatHistory:
    if token == 0:
        user_tokens = estimate_tokens(user_message)
        agent_tokens = estimate_tokens(agent_message)
        token = user_tokens + agent_tokens

    topic = extract_topic_from_message(agent_message)
    if topic:
        await update_session_async(session_id, topic=topic)

    sql = f"""
    INSERT INTO {HISTORY_TABLE} (
        session_id,
        user_message,
        agent_message,
        token
    )
    VALUES (%s, %s, %s, %s)
    RETURNING id, session_id, user_message, agent_message, token, created_at
    """
    result = await execute_query(
        sql,
        (session_id, user_message, agent_message, token),
    )
    if not result:
        raise Exception('Failed to create chat history record')

    await update_session_tokens_async(session_id)
    return ChatHistory.from_dict(result[0])


async def get_chat_history_async(
    session_id: str,
    limit: int = 30,
) -> list[ChatHistory]:
    sql = f"""
    SELECT id, session_id, user_message, agent_message, token, created_at
    FROM (
        SELECT id, session_id, user_message, agent_message, token, created_at
        FROM {HISTORY_TABLE}
        WHERE session_id = %s
        ORDER BY created_at DESC
        LIMIT %s
    ) AS recent_records
    ORDER BY created_at ASC
    """
    result = await execute_query(sql, (session_id, limit))
    if result:
        return [ChatHistory.from_dict(row) for row in result]
    return []


async def get_or_create_session_async(
    session_id: str,
    topic: str = None,
) -> Session:
    existing_session = await get_session_async(session_id)
    if existing_session:
        return existing_session
    if topic is None:
        topic = f'conversation: {session_id.split("-")[-1]}'
    return await create_session_async(session_id, topic)


__all__ = [
    'create_session_async',
    'update_session_async',
    'get_session_async',
    'get_or_create_session_async',
    'add_chat_history_async',
    'get_chat_history_async',
]
