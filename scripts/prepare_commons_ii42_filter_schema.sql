\set ON_ERROR_STOP on

-- Prepare only the PostgreSQL metadata contract required by current II42
-- filtered top-k. This does not create, rename, or drop an II42 index.
--
-- The ALTER may rewrite an existing PubMed heap. Keep all generated columns in
-- one statement so a database missing all three columns performs at most one
-- rewrite. The short lock timeout prevents deployment from silently blocking
-- foreground traffic while waiting for the initial table lock.

SET lock_timeout = '5s';

ALTER TABLE commons.data_pubmed
    ADD COLUMN IF NOT EXISTS publish_date_start_bound integer
    GENERATED ALWAYS AS (
        CASE
            WHEN ((publish_date / 100) % 100) = 0
                THEN (publish_date / 10000) * 10000 + 101
            WHEN (publish_date % 100) = 0
                THEN (publish_date / 100) * 100 + 1
            ELSE publish_date
        END
    ) STORED,
    ADD COLUMN IF NOT EXISTS publish_date_end_bound integer
    GENERATED ALWAYS AS (
        CASE
            WHEN ((publish_date / 100) % 100) = 0
                THEN (publish_date / 10000) * 10000 + 1231
            WHEN (publish_date % 100) = 0
                THEN (publish_date / 100) * 100 + 31
            ELSE publish_date
        END
    ) STORED,
    ADD COLUMN IF NOT EXISTS publish_date_has_day boolean
    GENERATED ALWAYS AS ((publish_date % 100) <> 0) STORED;

DO $$
DECLARE
    mismatched_columns text[];
BEGIN
    SELECT array_agg(attname ORDER BY attname)
    INTO mismatched_columns
    FROM pg_attribute
    WHERE attrelid = 'commons.data_pubmed'::regclass
        AND attname IN (
            'publish_date_start_bound',
            'publish_date_end_bound',
            'publish_date_has_day'
        )
        AND attgenerated <> 's';

    IF mismatched_columns IS NOT NULL THEN
        RAISE EXCEPTION
            'commons.data_pubmed has non-generated filter columns: %',
            array_to_string(mismatched_columns, ', ')
            USING HINT = (
                'Drop or rebuild these columns during maintenance before '
                    'creating II42 candidate indexes.'
            );
    END IF;
END $$;

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_pubmed__publish_date_start_bound__idx
ON commons.data_pubmed (publish_date_start_bound);

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_pubmed__publish_date_end_bound__idx
ON commons.data_pubmed (publish_date_end_bound);
