#!/usr/bin/env bash
set -euo pipefail

OUTPUT_DIR=${1:-snapshots}
mkdir -p "${OUTPUT_DIR}"

POSTGRES_HOST=${POSTGRES_HOST:?"POSTGRES_HOST environment variable is required"}
POSTGRES_PORT=${POSTGRES_PORT:-5432}
POSTGRES_USER=${POSTGRES_USER:?"POSTGRES_USER environment variable is required"}
POSTGRES_PASSWORD=${POSTGRES_PASSWORD:?"POSTGRES_PASSWORD environment variable is required"}
POSTGRES_DB=${POSTGRES_DB:?"POSTGRES_DB environment variable is required"}

export PGHOST="${POSTGRES_HOST}"
export PGPORT="${POSTGRES_PORT}"
export PGUSER="${POSTGRES_USER}"
export PGPASSWORD="${POSTGRES_PASSWORD}"
export PGDATABASE="${POSTGRES_DB}"

ABSTRACT_DUMP="${OUTPUT_DIR}/pubmed_ts_pubmed_embed_abstract_dump.csv.gz"
BODY_DUMP="${OUTPUT_DIR}/pubmed_ts_pubmed_embed_body_sections_dump.csv.gz"

PSQL_CMD=(psql -v ON_ERROR_STOP=1)

echo "> Dumping abstract embeddings to ${ABSTRACT_DUMP}"
"${PSQL_CMD[@]}" -c "\\copy (\
    SELECT article_id, vector::vector::text AS vector\
    FROM pubmed.ts_pubmed_embed_abstract\
    ORDER BY article_id\
) TO STDOUT WITH (FORMAT CSV, HEADER TRUE)" | gzip > "${ABSTRACT_DUMP}"

echo "> Dumping body section embeddings to ${BODY_DUMP}"
"${PSQL_CMD[@]}" -c "\\copy (\
    SELECT article_id,\
           conclusion_vector::vector::text AS conclusion_vector,\
           discussion_vector::vector::text AS discussion_vector,\
           introduction_vector::vector::text AS introduction_vector,\
           methods_vector::vector::text AS methods_vector,\
           results_vector::vector::text AS results_vector\
    FROM pubmed.ts_pubmed_embed_body_sections\
    ORDER BY article_id\
) TO STDOUT WITH (FORMAT CSV, HEADER TRUE)" | gzip > "${BODY_DUMP}"

echo "> Done."
