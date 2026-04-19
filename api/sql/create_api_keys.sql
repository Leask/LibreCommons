-- Create user_keys table for persistent API key management.
-- Run this script against the same PostgreSQL database used by the API server.

CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE SCHEMA IF NOT EXISTS commons;

CREATE TABLE IF NOT EXISTS commons.user_keys (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_sub text NOT NULL,
    key_prefix varchar(32) NOT NULL,
    key_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    revoked_at timestamptz,
    CONSTRAINT user_keys_key_prefix_key UNIQUE (key_prefix),
    CONSTRAINT user_keys_revoked_after_created CHECK (revoked_at IS NULL OR revoked_at >= created_at)
);

CREATE INDEX IF NOT EXISTS user_keys__user_sub__idx
ON commons.user_keys (user_sub);

CREATE INDEX IF NOT EXISTS user_keys__active__idx
ON commons.user_keys (user_sub)
WHERE revoked_at IS NULL;

CREATE INDEX IF NOT EXISTS user_keys__key_prefix__idx
ON commons.user_keys (key_prefix);
