-- Usage tracking tables for per-user quotas.
-- Run against the same PostgreSQL database as the API server.

CREATE SCHEMA IF NOT EXISTS commons;

CREATE TABLE IF NOT EXISTS commons.user_usage (
    user_sub text NOT NULL,
    period_start date NOT NULL,
    search_requests integer NOT NULL DEFAULT 0,
    search_tokens bigint NOT NULL DEFAULT 0,
    a2a_messages integer NOT NULL DEFAULT 0,
    a2a_tokens bigint NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_sub, period_start),
    CONSTRAINT user_usage_search_requests_nonnegative CHECK (search_requests >= 0),
    CONSTRAINT user_usage_search_tokens_nonnegative CHECK (search_tokens >= 0),
    CONSTRAINT user_usage_a2a_messages_nonnegative CHECK (a2a_messages >= 0),
    CONSTRAINT user_usage_a2a_tokens_nonnegative CHECK (a2a_tokens >= 0)
);

CREATE INDEX IF NOT EXISTS user_usage__period_start__idx
ON commons.user_usage (period_start);

CREATE TABLE IF NOT EXISTS commons.user_usage_limits (
    user_sub text PRIMARY KEY,
    plan_code text NOT NULL DEFAULT 'free',
    search_request_limit integer,
    search_token_limit bigint,
    a2a_message_limit integer,
    a2a_token_limit bigint,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT user_usage_limits_search_request_limit_positive CHECK (search_request_limit IS NULL OR search_request_limit >= 0),
    CONSTRAINT user_usage_limits_search_token_limit_positive CHECK (search_token_limit IS NULL OR search_token_limit >= 0),
    CONSTRAINT user_usage_limits_a2a_message_limit_positive CHECK (a2a_message_limit IS NULL OR a2a_message_limit >= 0),
    CONSTRAINT user_usage_limits_a2a_token_limit_positive CHECK (a2a_token_limit IS NULL OR a2a_token_limit >= 0)
);

CREATE OR REPLACE FUNCTION commons.touch_user_usage_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trig_touch_user_usage ON commons.user_usage;
CREATE TRIGGER trig_touch_user_usage
BEFORE UPDATE ON commons.user_usage
FOR EACH ROW
EXECUTE FUNCTION commons.touch_user_usage_updated_at();

DROP TRIGGER IF EXISTS trig_touch_user_usage_limits ON commons.user_usage_limits;
CREATE TRIGGER trig_touch_user_usage_limits
BEFORE UPDATE ON commons.user_usage_limits
FOR EACH ROW
EXECUTE FUNCTION commons.touch_user_usage_updated_at();
