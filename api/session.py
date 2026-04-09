from datetime import datetime
from typing import Optional, Dict, Any

from lib.db import execute_query
from lib.retrieval import is_valid_uuid


_session_schema_ready = False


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

    sql = """
    INSERT INTO sc_sessions (session_id, topic, token, created_at, updated_at)
    VALUES (%s, %s, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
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

    update_fields.append('updated_at = CURRENT_TIMESTAMP')
    values.append(session_id)

    sql = f"""
    UPDATE sc_sessions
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
    sql = """
    SELECT id, session_id, topic, token, created_at, updated_at
    FROM sc_sessions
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

    sessions_sql = """
    CREATE TABLE IF NOT EXISTS sc_sessions (
        id BIGSERIAL PRIMARY KEY,
        session_id UUID NOT NULL UNIQUE,
        topic VARCHAR(140) NOT NULL,
        token INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """
    history_sql = """
    CREATE TABLE IF NOT EXISTS sc_history (
        id BIGSERIAL PRIMARY KEY,
        session_id UUID NOT NULL,
        user_message TEXT NOT NULL,
        agent_message TEXT NOT NULL,
        token INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """
    await execute_query(sessions_sql, access_mode='primary')
    await execute_query(history_sql, access_mode='primary')

    sessions_index_sqls = [
        'CREATE INDEX IF NOT EXISTS sc_sessions_session_id_index ON sc_sessions (session_id)',
        'CREATE INDEX IF NOT EXISTS sc_sessions_created_at_index ON sc_sessions (created_at)',
        'CREATE INDEX IF NOT EXISTS sc_sessions_updated_at_index ON sc_sessions (updated_at)',
        'CREATE INDEX IF NOT EXISTS sc_sessions_topic_index ON sc_sessions (topic)',
    ]
    history_index_sqls = [
        'CREATE INDEX IF NOT EXISTS sc_history_session_id_index ON sc_history (session_id)',
        'CREATE INDEX IF NOT EXISTS sc_history_created_at_index ON sc_history (created_at)',
        'CREATE INDEX IF NOT EXISTS sc_history_token_index ON sc_history (token)',
    ]
    for index_sql in sessions_index_sqls + history_index_sqls:
        await execute_query(index_sql, access_mode='primary')

    _session_schema_ready = True


async def _ensure_session_table_async() -> None:
    # Provision session schema during service startup instead of on request
    # paths to avoid DDL under traffic.
    return None


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


async def update_session_tokens_async(session_id: str) -> None:
    sql = """
    UPDATE sc_sessions
    SET token = (
        SELECT COALESCE(SUM(token), 0)
        FROM sc_history
        WHERE session_id = %s
    ),
    updated_at = CURRENT_TIMESTAMP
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

    sql = """
    INSERT INTO sc_history (session_id, user_message, agent_message, token, created_at)
    VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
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
    sql = """
    SELECT id, session_id, user_message, agent_message, token, created_at
    FROM (
        SELECT id, session_id, user_message, agent_message, token, created_at
        FROM sc_history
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


async def get_chat_history_count_async(session_id: str) -> int:
    sql = """
    SELECT COUNT(*) as count
    FROM sc_history
    WHERE session_id = %s
    """
    result = await execute_query(sql, (session_id,))
    if result:
        return result[0]['count']
    return 0


async def get_total_tokens_for_session_async(session_id: str) -> int:
    sql = """
    SELECT COALESCE(SUM(token), 0) as total_tokens
    FROM sc_history
    WHERE session_id = %s
    """
    result = await execute_query(sql, (session_id,))
    if result:
        return result[0]['total_tokens']
    return 0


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
    'get_chat_history_count_async',
    'get_total_tokens_for_session_async',
]
