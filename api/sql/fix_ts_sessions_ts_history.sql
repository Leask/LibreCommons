BEGIN;

CREATE EXTENSION IF NOT EXISTS citext;

ALTER TABLE commons.agent_sessions
    ALTER COLUMN created_at TYPE timestamptz
    USING created_at AT TIME ZONE 'America/Toronto';

ALTER TABLE commons.agent_sessions
    ALTER COLUMN updated_at TYPE timestamptz
    USING updated_at AT TIME ZONE 'America/Toronto';

ALTER TABLE commons.agent_sessions
    ALTER COLUMN created_at SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE commons.agent_sessions
    ALTER COLUMN updated_at SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE commons.agent_sessions
    ALTER COLUMN topic TYPE public.citext
    USING topic::public.citext;

ALTER TABLE commons.agent_sessions
    DROP CONSTRAINT IF EXISTS agent_sessions_topic_length_check;

ALTER TABLE commons.agent_sessions
    ADD CONSTRAINT agent_sessions_topic_length_check
    CHECK (char_length(topic::text) <= 140);

CREATE OR REPLACE FUNCTION commons.touch_agent_sessions_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trig_touch_agent_sessions
ON commons.agent_sessions;

CREATE TRIGGER trig_touch_agent_sessions
BEFORE UPDATE ON commons.agent_sessions
FOR EACH ROW
EXECUTE FUNCTION commons.touch_agent_sessions_updated_at();

COMMIT;

BEGIN;

ALTER TABLE commons.agent_history
    ALTER COLUMN created_at TYPE timestamptz
    USING created_at AT TIME ZONE 'America/Toronto';

ALTER TABLE commons.agent_history
    ALTER COLUMN created_at SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE commons.agent_history
    ADD CONSTRAINT agent_history_session_id_fkey
    FOREIGN KEY (session_id)
    REFERENCES commons.agent_sessions (session_id)
    ON DELETE CASCADE;

COMMIT;
