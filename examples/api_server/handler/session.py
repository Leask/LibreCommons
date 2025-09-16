from datetime import datetime
from typing import Optional, Dict, Any
from .db import execute_query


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


def update_session(session_id: str, topic: Optional[str] = None, token: Optional[int] = None) -> Optional[Session]:
    """
    Update an existing session.

    Args:
        session_id: UUID string of the session to update
        topic: Optional new topic (max 140 characters)
        token: Optional new token count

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

    if token is not None:
        update_fields.append("token = %s")
        values.append(token)

    if not update_fields:
        raise ValueError("At least one field (topic or token) must be provided for update")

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
    """Ensure the sc_sessions table exists with proper structure."""
    sql = """
    CREATE TABLE IF NOT EXISTS sc_sessions (
        id BIGSERIAL PRIMARY KEY,
        session_id UUID NOT NULL UNIQUE,
        topic VARCHAR(140) NOT NULL,
        token INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """

    # Create table
    execute_query(sql)

    # Create indexes
    index_sqls = [
        "CREATE INDEX IF NOT EXISTS sc_sessions_session_id_index ON sc_sessions (session_id)",
        "CREATE INDEX IF NOT EXISTS sc_sessions_created_at_index ON sc_sessions (created_at)",
        "CREATE INDEX IF NOT EXISTS sc_sessions_updated_at_index ON sc_sessions (updated_at)",
        "CREATE INDEX IF NOT EXISTS sc_sessions_topic_index ON sc_sessions (topic)"
    ]

    for index_sql in index_sqls:
        execute_query(index_sql)
