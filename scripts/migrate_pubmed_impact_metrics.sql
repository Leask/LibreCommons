DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_attribute
        WHERE attrelid = 'commons.data_arxiv'::regclass
          AND attname = 'citation_count'
          AND atttypid <> 'pg_catalog.int4'::regtype
          AND NOT attisdropped
    ) THEN
        ALTER TABLE commons.data_arxiv
            ALTER COLUMN citation_count TYPE integer
            USING citation_count::integer;
    END IF;
END $$;

ALTER TABLE commons.data_pubmed
    ADD COLUMN IF NOT EXISTS citation_count integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS citation_score real NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS impact_score real NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS impact_meta jsonb NOT NULL DEFAULT '{}'::jsonb;

UPDATE commons.data_pubmed
SET reference_count = 0
WHERE reference_count IS NULL;

UPDATE commons.data_pubmed
SET citation_count = 0
WHERE citation_count IS NULL;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_attribute
        WHERE attrelid = 'commons.data_pubmed'::regclass
          AND attname = 'reference_count'
          AND atttypid <> 'pg_catalog.int4'::regtype
          AND NOT attisdropped
    ) THEN
        ALTER TABLE commons.data_pubmed
            ALTER COLUMN reference_count TYPE integer
            USING reference_count::integer;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_attribute
        WHERE attrelid = 'commons.data_pubmed'::regclass
          AND attname = 'citation_count'
          AND atttypid <> 'pg_catalog.int4'::regtype
          AND NOT attisdropped
    ) THEN
        ALTER TABLE commons.data_pubmed
            ALTER COLUMN citation_count TYPE integer
            USING citation_count::integer;
    END IF;
END $$;

ALTER TABLE commons.data_pubmed
    ALTER COLUMN reference_count SET DEFAULT 0,
    ALTER COLUMN reference_count SET NOT NULL,
    ALTER COLUMN citation_count SET DEFAULT 0,
    ALTER COLUMN citation_count SET NOT NULL,
    ALTER COLUMN citation_score SET DEFAULT 0,
    ALTER COLUMN citation_score SET NOT NULL,
    ALTER COLUMN impact_score SET DEFAULT 0,
    ALTER COLUMN impact_score SET NOT NULL,
    ALTER COLUMN impact_meta SET DEFAULT '{}'::jsonb,
    ALTER COLUMN impact_meta SET NOT NULL;

ANALYZE commons.data_arxiv (citation_count);

ANALYZE commons.data_pubmed (
    pmcid,
    pmid,
    doi,
    publish_date,
    updated_at,
    reference_count,
    citation_count,
    citation_score,
    impact_score
);
