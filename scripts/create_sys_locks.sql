CREATE TABLE IF NOT EXISTS commons.sys_locks (
    lock_key TEXT PRIMARY KEY,
    next_allowed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_acquired_at TIMESTAMPTZ NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_error_at TIMESTAMPTZ NULL,
    last_error_message TEXT NULL
);
