#!/usr/bin/env bash
set -euo pipefail

# Usage:
#   ./dump_pubmed_embeddings.sh /path/to/outdir
#
# Required env:
#   POSTGRES_HOST, POSTGRES_PORT, POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB

OUTDIR="${1:-}"
if [[ -z "${OUTDIR}" ]]; then
  echo "Usage: $0 <output-dir>"
  exit 1
fi

: "${POSTGRES_HOST:?Set POSTGRES_HOST}"
: "${POSTGRES_PORT:?Set POSTGRES_PORT}"
: "${POSTGRES_USER:?Set POSTGRES_USER}"
: "${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD}"
: "${POSTGRES_DB:?Set POSTGRES_DB}"

mkdir -p "$OUTDIR"

# Map to libpq so psql connects automatically
export PGHOST="$POSTGRES_HOST"
export PGPORT="$POSTGRES_PORT"
export PGUSER="$POSTGRES_USER"
export PGPASSWORD="$POSTGRES_PASSWORD"
export PGDATABASE="$POSTGRES_DB"

# Pick compressor
if command -v pigz >/dev/null 2>&1; then
  COMP="pigz -c"
else
  COMP="gzip -c"
fi

TS="$(date +%Y%m%d_%H%M%S)"

psql -v ON_ERROR_STOP=1 \
     -v COMP="$COMP" \
     -v OUTDIR="$OUTDIR" \
     -v TS="$TS" <<'PSQL_CMDS'
\set QUIET 1

-- Faster streaming & read-only snapshot for consistency
SET statement_timeout = '0';
SET lock_timeout = '0';
SET work_mem = '256MB';
SET maintenance_work_mem = '1GB';
SET synchronous_commit = off;
SET default_statistics_target = 1000;

BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;

-- Build full program strings inside psql to avoid quoting/concat pitfalls
\set comp :'COMP'
\set outdir :'OUTDIR'
\set ts :'TS'

\set abs_file :outdir '/ts_pubmed_embed_abstract_srv.' :ts '.bin.gz'
\set abs_prog :comp ' > ' :abs_file

\set body_file :outdir '/ts_pubmed_embed_body_sections_srv.' :ts '.bin.gz'
\set body_prog :comp ' > ' :body_file

\echo Exporting: pubmed.ts_pubmed_embed_abstract_srv
\copy (
  SELECT *
  FROM pubmed.ts_pubmed_embed_abstract_srv
  ORDER BY article_id
) TO PROGRAM :'abs_prog' WITH (FORMAT binary);

\echo Exporting: pubmed.ts_pubmed_embed_body_sections_srv
\copy (
  SELECT *
  FROM pubmed.ts_pubmed_embed_body_sections_srv
  ORDER BY article_id
) TO PROGRAM :'body_prog' WITH (FORMAT binary);

COMMIT;
\echo Done.
PSQL_CMDS

# Optional counts file for verification
psql -Atc "SELECT 'abstract', COUNT(*) FROM pubmed.ts_pubmed_embed_abstract_srv
           UNION ALL
           SELECT 'body', COUNT(*) FROM pubmed.ts_pubmed_embed_body_sections_srv" \
  > "${OUTDIR}/counts.${TS}.txt"

echo "Wrote:"
ls -lh "${OUTDIR}/"*.${TS}.bin.gz || true
echo "Counts in ${OUTDIR}/counts.${TS}.txt"
