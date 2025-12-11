BEGIN;

ALTER TABLE sc_sessions
    ALTER COLUMN created_at TYPE timestamptz
    USING created_at AT TIME ZONE 'UTC';

ALTER TABLE sc_sessions
    ALTER COLUMN updated_at TYPE timestamptz
    USING updated_at AT TIME ZONE 'UTC';

ALTER TABLE sc_sessions
    ALTER COLUMN created_at SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE sc_sessions
    ALTER COLUMN updated_at SET DEFAULT CURRENT_TIMESTAMP;

COMMIT;

BEGIN;

ALTER TABLE sc_history
    ALTER COLUMN created_at TYPE timestamptz
    USING created_at AT TIME ZONE 'UTC';

ALTER TABLE sc_history
    ALTER COLUMN created_at SET DEFAULT CURRENT_TIMESTAMP;

COMMIT;
