from datetime import datetime
from typing import Optional, Dict, Any
from .db import execute_query
from .shared import is_valid_uuid


class Session:
    """Session management class for handling user sessions."""

    def __init__(self, id: int = None, session_id: str = None, topic: str = None,
                 token: int = 0, created_at: datetime = None, updated_at: datetime = None):
        self.id = id
        self.session_id = session_id
        self.topic = topic
        self.token = token
        self.created_at = created_at
        self.updated_at = updated_at

    def to_dict(self) -> Dict[str, Any]:
        """Convert session object to dictionary."""
        return {
            'id': self.id,
            'session_id': self.session_id,
            'topic': self.topic,
            'token': self.token,
            'created_at': self.created_at,
            'updated_at': self.updated_at
        }

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> 'Session':
        """Create Session object from dictionary."""
        return Session(
            id=data.get('id'),
            session_id=data.get('session_id'),
            topic=data.get('topic'),
            token=data.get('token', 0),
            created_at=data.get('created_at'),
            updated_at=data.get('updated_at')
        )


class ChatHistory:
    """Chat history management class for handling conversation records."""

    def __init__(self, id: int = None, session_id: str = None, user_message: str = None,
                 agent_message: str = None, token: int = 0, created_at: datetime = None):
        self.id = id
        self.session_id = session_id
        self.user_message = user_message
        self.agent_message = agent_message
        self.token = token
        self.created_at = created_at

    def to_dict(self) -> Dict[str, Any]:
        """Convert chat history object to dictionary."""
        return {
            'id': self.id,
            'session_id': self.session_id,
            'user_message': self.user_message,
            'agent_message': self.agent_message,
            'token': self.token,
            'created_at': self.created_at
        }

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> 'ChatHistory':
        """Create ChatHistory object from dictionary."""
        return ChatHistory(
            id=data.get('id'),
            session_id=data.get('session_id'),
            user_message=data.get('user_message'),
            agent_message=data.get('agent_message'),
            token=data.get('token', 0),
            created_at=data.get('created_at')
        )


def create_session(session_id: str, topic: str) -> Session:
    """
    Create a new session in the database.

    Args:
        session_id: UUID string for the session
        topic: Topic string (max 140 characters)

    Returns:
        Session object with the created session data
    """
    # Validate topic length
    if len(topic) > 140:
        raise ValueError("Topic must be 140 characters or less")

    # Create session table if it doesn't exist
    _ensure_session_table()

    # Insert new session
    sql = """
    INSERT INTO sc_sessions (session_id, topic, token, created_at, updated_at)
    VALUES (%s, %s, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
    RETURNING id, session_id, topic, token, created_at, updated_at
    """

    result = execute_query(sql, (session_id, topic))

    if result and len(result) > 0:
        row = result[0]
        return Session(
            id=row['id'],
            session_id=row['session_id'],
            topic=row['topic'],
            token=row['token'],
            created_at=row['created_at'],
            updated_at=row['updated_at']
        )
    else:
        raise Exception("Failed to create session")


def update_session(session_id: str, topic: Optional[str] = None) -> Optional[Session]:
    """
    Update an existing session.

    Args:
        session_id: UUID string of the session to update
        topic: Optional new topic (max 140 characters)

    Returns:
        Updated Session object or None if session not found
    """
    # Validate topic length if provided
    if topic is not None and len(topic) > 140:
        raise ValueError("Topic must be 140 characters or less")

    # Build dynamic update query
    update_fields = []
    values = []

    if topic is not None:
        update_fields.append("topic = %s")
        values.append(topic)

    if not update_fields:
        raise ValueError("At least one field must be provided for update")

    # Always update the updated_at timestamp
    update_fields.append("updated_at = CURRENT_TIMESTAMP")
    values.append(session_id)

    sql = f"""
    UPDATE sc_sessions
    SET {', '.join(update_fields)}
    WHERE session_id = %s
    RETURNING id, session_id, topic, token, created_at, updated_at
    """

    result = execute_query(sql, values)

    if result and len(result) > 0:
        row = result[0]
        return Session(
            id=row['id'],
            session_id=row['session_id'],
            topic=row['topic'],
            token=row['token'],
            created_at=row['created_at'],
            updated_at=row['updated_at']
        )
    else:
        return None


def get_session(session_id: str) -> Optional[Session]:
    """
    Retrieve a session by session_id.

    Args:
        session_id: UUID string of the session to retrieve

    Returns:
        Session object or None if not found
    """
    if not is_valid_uuid(session_id):
        return None
    # Ensure tables exist
    _ensure_session_table()
    sql = """
    SELECT id, session_id, topic, token, created_at, updated_at
    FROM sc_sessions
    WHERE session_id = %s
    """

    result = execute_query(sql, (session_id,))

    if result and len(result) > 0:
        row = result[0]
        return Session(
            id=row['id'],
            session_id=row['session_id'],
            topic=row['topic'],
            token=row['token'],
            created_at=row['created_at'],
            updated_at=row['updated_at']
        )
    else:
        return None


def _ensure_session_table():
    """Ensure the sc_sessions and sc_history tables exist with proper structure."""
    # Create sc_sessions table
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

    # Create sc_history table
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

    # Create tables
    execute_query(sessions_sql)
    execute_query(history_sql)

    # Create indexes for sc_sessions
    sessions_index_sqls = [
        "CREATE INDEX IF NOT EXISTS sc_sessions_session_id_index ON sc_sessions (session_id)",
        "CREATE INDEX IF NOT EXISTS sc_sessions_created_at_index ON sc_sessions (created_at)",
        "CREATE INDEX IF NOT EXISTS sc_sessions_updated_at_index ON sc_sessions (updated_at)",
        "CREATE INDEX IF NOT EXISTS sc_sessions_topic_index ON sc_sessions (topic)"
    ]

    # Create indexes for sc_history
    history_index_sqls = [
        "CREATE INDEX IF NOT EXISTS sc_history_session_id_index ON sc_history (session_id)",
        "CREATE INDEX IF NOT EXISTS sc_history_created_at_index ON sc_history (created_at)",
        "CREATE INDEX IF NOT EXISTS sc_history_token_index ON sc_history (token)"
    ]

    # Create all indexes
    for index_sql in sessions_index_sqls + history_index_sqls:
        execute_query(index_sql)


def estimate_tokens(text: str) -> int:
    """
    Estimate token count for a given text.
    This is a simple approximation: roughly 4 characters per token for English text.
    """
    if not text:
        return 0
    # Simple estimation: ~4 characters per token for English text
    return max(1, len(text) // 4)


def update_session_tokens(session_id: str) -> None:
    """
    Update the total token count for a session by summing all chat history tokens.

    Args:
        session_id: UUID string of the session
    """
    # Calculate total tokens for this session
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

    execute_query(sql, (session_id, session_id))


def extract_topic_from_message(message: str) -> str:
    """
    Extract topic from agent message containing 'Change topic to:' instruction.
    Processes the message line by line to find the topic change instruction.

    Args:
        message: Agent message content

    Returns:
        Extracted topic string, or None if no topic found
    """
    import re

    # Split message into lines and check each line
    lines = message.split('\n')
    for line in lines:
        # Look for "Change topic to: topic" pattern in each line
        match = re.search(r'Change topic to:\s*(.+)', line.strip(), re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return None


def add_chat_history(session_id: str, user_message: str, agent_message: str, token: int = 0) -> ChatHistory:
    """
    Add a new chat history record to the database.

    Args:
        session_id: UUID string of the session
        user_message: User's message content
        agent_message: Agent's response content
        token: Token count for this conversation turn (default: 0, will be estimated if 0)

    Returns:
        ChatHistory object with the created record
    """

    # Estimate token count if not provided
    if token == 0:
        user_tokens = estimate_tokens(user_message)
        agent_tokens = estimate_tokens(agent_message)
        token = user_tokens + agent_tokens

    # Check for topic change in agent message
    topic = extract_topic_from_message(agent_message)
    if topic:
        # Update session topic using unified updater
        update_session(session_id, topic=topic)

    # Insert new chat history record
    sql = """
    INSERT INTO sc_history (session_id, user_message, agent_message, token, created_at)
    VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
    RETURNING id, session_id, user_message, agent_message, token, created_at
    """

    result = execute_query(sql, (session_id, user_message, agent_message, token))

    if result and len(result) > 0:
        row = result[0]

        # Update session total token count
        update_session_tokens(session_id)

        return ChatHistory(
            id=row['id'],
            session_id=row['session_id'],
            user_message=row['user_message'],
            agent_message=row['agent_message'],
            token=row['token'],
            created_at=row['created_at']
        )
    else:
        raise Exception("Failed to create chat history record")


def get_chat_history(session_id: str, limit: int = 30) -> list[ChatHistory]:
    """
    Retrieve chat history for a specific session.

    Args:
        session_id: UUID string of the session
        limit: Limit on number of records to return (default: 30, most recent records)

    Returns:
        List of ChatHistory objects for the session in chronological order
    """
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

    result = execute_query(sql, (session_id, limit))

    if result:
        return [ChatHistory.from_dict(row) for row in result]
    else:
        return []


def get_chat_history_count(session_id: str) -> int:
    """
    Get the count of chat history records for a session.

    Args:
        session_id: UUID string of the session

    Returns:
        Number of chat history records for the session
    """
    sql = """
    SELECT COUNT(*) as count
    FROM sc_history
    WHERE session_id = %s
    """

    result = execute_query(sql, (session_id,))

    if result and len(result) > 0:
        return result[0]['count']
    else:
        return 0


def get_total_tokens_for_session(session_id: str) -> int:
    """
    Get the total token count for all chat history in a session.

    Args:
        session_id: UUID string of the session

    Returns:
        Total token count for the session
    """
    sql = """
    SELECT COALESCE(SUM(token), 0) as total_tokens
    FROM sc_history
    WHERE session_id = %s
    """

    result = execute_query(sql, (session_id,))

    if result and len(result) > 0:
        return result[0]['total_tokens']
    else:
        return 0


def get_or_create_session(session_id: str, topic: str = None) -> Session:
    """
    Get an existing session or create a new one if it doesn't exist.

    Args:
        session_id: UUID string of the session
        topic: Topic for the session (required if creating new session)

    Returns:
        Session object (existing or newly created)
    """
    # Try to get existing session
    existing_session = get_session(session_id)

    if existing_session:
        return existing_session

    # Session doesn't exist, create a new one
    if topic is None:
        # Use the last part of UUID as topic
        topic = f"conversation: {session_id.split('-')[-1]}"

    return create_session(session_id, topic)


__all__ = [
    "create_session",
    "update_session",
    "get_session",
    "get_or_create_session",
    "add_chat_history",
    "get_chat_history",
    "get_chat_history_count",
    "get_total_tokens_for_session",
]
