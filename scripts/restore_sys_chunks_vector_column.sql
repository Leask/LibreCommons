ALTER TABLE commons.sys_chunks
ADD COLUMN IF NOT EXISTS vector halfvec(256);

DELETE FROM commons.sys_chunks
WHERE vector IS NULL;

ALTER TABLE commons.sys_chunks
ALTER COLUMN vector SET NOT NULL;
