import json
from datetime import date
from typing import Any, Callable, Literal, Optional, Sequence

from lib.db import (
    build_phrase_query,
    execute_query,
    normalize_keywords,
    table_name,
)


def range_value_to_date(range_value: int) -> Optional[date]:
    if not range_value:
        return None
    digits = f'{int(range_value):08d}'
    year = int(digits[:4])
    month = int(digits[4:6])
    day = int(digits[6:8])
    return date(year, month, day)


def hybrid_vector_component_sql(
    distance_expr: str = 'vector_distance',
    vector_sim_expr: str = 'vector_sim',
    *,
    full_distance: float,
    zero_distance: float,
) -> str:
    full_distance_sql = f'{float(full_distance):.2f}'
    zero_distance_sql = f'{float(zero_distance):.2f}'
    return (
        'COALESCE(\n'
        '        (\n'
        '            CASE\n'
        f'                WHEN {distance_expr} <= {full_distance_sql}::real\n'
        '                    THEN 1.0::double precision\n'
        f'                WHEN {distance_expr} >= {zero_distance_sql}::real\n'
        '                    THEN 0.0::double precision\n'
        '                ELSE (\n'
        f'                    {zero_distance_sql}::double precision\n'
        f'                        - {distance_expr}::double precision\n'
        '                ) / (\n'
        f'                    {zero_distance_sql}::double precision\n'
        f'                        - {full_distance_sql}::double precision\n'
        '                )\n'
        '            END\n'
        '        ) * COALESCE(\n'
        f'            SQRT({vector_sim_expr}),\n'
        '            0.0::double precision\n'
        '        ),\n'
        '        0.0::double precision\n'
        '        )'
    )


def hybrid_bm25_component_sql(
    bm25_norm_expr: str = 'bm25_norm',
    *,
    weight: float,
) -> str:
    return (
        f'{float(weight):.1f}::double precision * COALESCE('
        f'{bm25_norm_expr}::double precision, '
        '0.0::double precision)'
    )


def hybrid_semantic_score_sql(
    vector_component_expr: str,
    bm25_component_expr: str,
    *,
    semantic_score_max: float,
) -> str:
    return (
        '(\n'
        f'            ({vector_component_expr})\n'
        f'                + ({bm25_component_expr})\n'
        '        ) / '
        f'{float(semantic_score_max):.1f}::double precision'
    )


def hybrid_linear_recency_score_sql(
    published_on_expr: str,
    *,
    window_days: int,
) -> str:
    capped_window_days = max(1, int(window_days))
    elapsed_days_sql = f"""LEAST(
        GREATEST(
            (CURRENT_DATE - {published_on_expr})::double precision,
            0.0::double precision
        ),
        {capped_window_days}::double precision
    )"""
    return f"""CASE
        WHEN {published_on_expr} IS NULL THEN 0.0::double precision
        ELSE GREATEST(
            0.0::double precision,
            1.0::double precision - (
                {elapsed_days_sql}
                    / {capped_window_days}::double precision
            )
        )
    END"""


def hybrid_weighted_fusion_sql(
    semantic_score_expr: str,
    recency_score_expr: str,
    *,
    semantic_weight: float,
    recency_weight: float,
) -> str:
    return (
        f'{float(semantic_weight):.2f}::double precision * '
        f'({semantic_score_expr})\n'
        f'                + {float(recency_weight):.2f}::double precision * '
        f'({recency_score_expr})'
    )


def template_upsert_query_cache(
    cache_table: str,
    query_key: str,
    result: Any,
) -> tuple[str, tuple[str, str]]:
    sql = (
        f'INSERT INTO {cache_table} (query, result, touched_at) '
        'VALUES (%s, %s::jsonb, NOW()) '
        'ON CONFLICT (query) DO UPDATE SET '
        'result = EXCLUDED.result, touched_at = NOW()'
    )
    return sql, (query_key, json.dumps(result))


def template_get_query_cache(
    cache_table: str,
    query_key: str,
) -> tuple[str, tuple[str]]:
    sql = (
        f'SELECT result FROM {cache_table} '
        "WHERE query = %s AND touched_at > NOW() - INTERVAL '1 week'"
    )
    return sql, (query_key,)


def build_upsert_arxiv_metadata_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        WITH raw AS (
            SELECT *
            FROM jsonb_to_recordset(%s::jsonb) AS item(
                id text,
                submitter text,
                authors jsonb,
                title text,
                comments text,
                journal_ref text,
                doi text,
                report_no text,
                categories jsonb,
                version integer,
                license text,
                abstract text,
                publish_date integer
            )
        ),
        prepared AS (
            SELECT
                NULLIF(btrim(id), '')::citext AS id,
                COALESCE(NULLIF(btrim(submitter), ''), '') AS submitter,
                COALESCE((
                    SELECT array_agg(btrim(value) ORDER BY ordinality)
                    FROM jsonb_array_elements_text(
                        COALESCE(authors, '[]'::jsonb)
                    ) WITH ORDINALITY AS author(value, ordinality)
                    WHERE btrim(value) <> ''
                ), ARRAY[]::text[]) AS authors,
                COALESCE(NULLIF(btrim(title), ''), '') AS title,
                COALESCE(NULLIF(btrim(comments), ''), '') AS comments,
                COALESCE(
                    NULLIF(btrim(journal_ref), ''),
                    ''
                ) AS journal_ref,
                COALESCE(NULLIF(btrim(doi), ''), '') AS doi,
                COALESCE(NULLIF(btrim(report_no), ''), '') AS report_no,
                COALESCE((
                    SELECT array_agg(btrim(value) ORDER BY ordinality)
                    FROM jsonb_array_elements_text(
                        COALESCE(categories, '[]'::jsonb)
                    ) WITH ORDINALITY AS category(value, ordinality)
                    WHERE btrim(value) <> ''
                ), ARRAY[]::text[]) AS categories,
                GREATEST(COALESCE(version, 1), 1)::smallint AS version,
                COALESCE(NULLIF(btrim(license), ''), '') AS license,
                COALESCE(NULLIF(btrim(abstract), ''), '') AS abstract,
                publish_date
            FROM raw
        )
        INSERT INTO {table_name} AS existing (
            id,
            submitter,
            authors,
            title,
            comments,
            journal_ref,
            doi,
            report_no,
            categories,
            version,
            license,
            abstract,
            publish_date,
            updated_at
        )
        SELECT
            id,
            submitter,
            authors,
            title,
            comments,
            journal_ref,
            doi,
            report_no,
            categories,
            version,
            license,
            abstract,
            publish_date,
            CURRENT_TIMESTAMP
        FROM prepared
        ON CONFLICT (id) DO UPDATE
        SET submitter = COALESCE(
                NULLIF(EXCLUDED.submitter, ''),
                existing.submitter
            ),
            authors = CASE
                WHEN cardinality(EXCLUDED.authors) > 0
                THEN EXCLUDED.authors
                ELSE existing.authors
            END,
            title = COALESCE(NULLIF(EXCLUDED.title, ''), existing.title),
            comments = COALESCE(
                NULLIF(EXCLUDED.comments, ''),
                existing.comments
            ),
            journal_ref = COALESCE(
                NULLIF(EXCLUDED.journal_ref, ''),
                existing.journal_ref
            ),
            doi = COALESCE(NULLIF(EXCLUDED.doi, ''), existing.doi),
            report_no = COALESCE(
                NULLIF(EXCLUDED.report_no, ''),
                existing.report_no
            ),
            categories = CASE
                WHEN cardinality(EXCLUDED.categories) > 0
                THEN EXCLUDED.categories
                ELSE existing.categories
            END,
            version = CASE
                WHEN EXCLUDED.version > existing.version
                THEN EXCLUDED.version
                ELSE existing.version
            END,
            license = COALESCE(
                NULLIF(EXCLUDED.license, ''),
                existing.license
            ),
            abstract = COALESCE(
                NULLIF(EXCLUDED.abstract, ''),
                existing.abstract
            ),
            publish_date = COALESCE(
                EXCLUDED.publish_date,
                existing.publish_date
            ),
            updated_at = CURRENT_TIMESTAMP
    """.strip()


def build_insert_arxiv_metadata_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        WITH raw AS (
            SELECT *
            FROM jsonb_to_recordset(%s::jsonb) AS item(
                id text,
                submitter text,
                authors jsonb,
                title text,
                comments text,
                journal_ref text,
                doi text,
                report_no text,
                categories jsonb,
                version integer,
                license text,
                abstract text,
                publish_date integer
            )
        ),
        prepared AS (
            SELECT
                NULLIF(btrim(id), '')::citext AS id,
                COALESCE(NULLIF(btrim(submitter), ''), '') AS submitter,
                COALESCE((
                    SELECT array_agg(btrim(value) ORDER BY ordinality)
                    FROM jsonb_array_elements_text(
                        COALESCE(authors, '[]'::jsonb)
                    ) WITH ORDINALITY AS author(value, ordinality)
                    WHERE btrim(value) <> ''
                ), ARRAY[]::text[]) AS authors,
                COALESCE(NULLIF(btrim(title), ''), '') AS title,
                COALESCE(NULLIF(btrim(comments), ''), '') AS comments,
                COALESCE(
                    NULLIF(btrim(journal_ref), ''),
                    ''
                ) AS journal_ref,
                COALESCE(NULLIF(btrim(doi), ''), '') AS doi,
                COALESCE(NULLIF(btrim(report_no), ''), '') AS report_no,
                COALESCE((
                    SELECT array_agg(btrim(value) ORDER BY ordinality)
                    FROM jsonb_array_elements_text(
                        COALESCE(categories, '[]'::jsonb)
                    ) WITH ORDINALITY AS category(value, ordinality)
                    WHERE btrim(value) <> ''
                ), ARRAY[]::text[]) AS categories,
                GREATEST(COALESCE(version, 1), 1)::smallint AS version,
                COALESCE(NULLIF(btrim(license), ''), '') AS license,
                COALESCE(NULLIF(btrim(abstract), ''), '') AS abstract,
                publish_date
            FROM raw
        )
        INSERT INTO {table_name} (
            id,
            submitter,
            authors,
            title,
            comments,
            journal_ref,
            doi,
            report_no,
            categories,
            version,
            license,
            abstract,
            publish_date,
            updated_at
        )
        SELECT
            id,
            submitter,
            authors,
            title,
            comments,
            journal_ref,
            doi,
            report_no,
            categories,
            version,
            license,
            abstract,
            publish_date,
            CURRENT_TIMESTAMP
        FROM prepared
        ON CONFLICT (id) DO NOTHING
    """.strip()


def build_upsert_pubmed_article_sql(
    *,
    table_name: str,
    open_access_observed: bool,
) -> str:
    open_access_columns = ', open_access' if open_access_observed else ''
    open_access_values = ', %s' if open_access_observed else ''
    open_access_update = (
        '                    open_access = EXCLUDED.open_access,\n'
        if open_access_observed else ''
    )
    return f"""
        INSERT INTO {table_name} AS existing
        (pmcid, pmid, doi, title, nlm_ta, journal_title, isbn,
         dates_json, subjects, categories, abstract,
         authors, reference_count{open_access_columns},
         publish_date,
         funding_statements, funders_json,
         license_text, license_href, license_type,
         copyright_statement, copyright_year, holder,
         permissions_extras,
         stored_files_json, self_uris_json, supplementary_json)
        VALUES (%s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s{open_access_values},
                %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s)
        ON CONFLICT (pmcid) DO UPDATE SET
            pmid = COALESCE(EXCLUDED.pmid, existing.pmid),
            doi = COALESCE(
                NULLIF(EXCLUDED.doi, ''),
                existing.doi
            ),
            title = COALESCE(
                NULLIF(EXCLUDED.title, ''),
                existing.title
            ),
            nlm_ta = COALESCE(EXCLUDED.nlm_ta, existing.nlm_ta),
            journal_title = COALESCE(
                NULLIF(EXCLUDED.journal_title, ''),
                existing.journal_title
            ),
            isbn = COALESCE(
                NULLIF(EXCLUDED.isbn, ''),
                existing.isbn
            ),
            dates_json = CASE
                WHEN EXCLUDED.dates_json IS NULL
                THEN existing.dates_json
                WHEN existing.dates_json IS NULL
                  OR existing.dates_json = 'null'::jsonb
                THEN EXCLUDED.dates_json
                WHEN jsonb_typeof(existing.dates_json) = 'object'
                  AND jsonb_typeof(EXCLUDED.dates_json) = 'object'
                THEN existing.dates_json || EXCLUDED.dates_json
                ELSE EXCLUDED.dates_json
            END,
            subjects = COALESCE(
                EXCLUDED.subjects,
                existing.subjects
            ),
            categories = CASE
                WHEN cardinality(EXCLUDED.categories) > 0
                THEN EXCLUDED.categories
                ELSE existing.categories
            END,
            abstract = COALESCE(
                NULLIF(EXCLUDED.abstract, ''),
                existing.abstract
            ),
            authors = CASE
                WHEN cardinality(EXCLUDED.authors) > 0
                THEN EXCLUDED.authors
                ELSE existing.authors
            END,
            reference_count = GREATEST(
                existing.reference_count::integer,
                COALESCE(EXCLUDED.reference_count, 0)::integer
            ),
{open_access_update}            publish_date = COALESCE(
                EXCLUDED.publish_date,
                existing.publish_date
            ),
            funding_statements = CASE
                WHEN cardinality(EXCLUDED.funding_statements) > 0
                THEN EXCLUDED.funding_statements
                ELSE existing.funding_statements
            END,
            funders_json = COALESCE(
                EXCLUDED.funders_json,
                existing.funders_json
            ),
            license_text = COALESCE(
                NULLIF(EXCLUDED.license_text, ''),
                existing.license_text
            ),
            license_href = COALESCE(
                NULLIF(EXCLUDED.license_href, ''),
                existing.license_href
            ),
            license_type = COALESCE(
                NULLIF(EXCLUDED.license_type, ''),
                existing.license_type
            ),
            copyright_statement = COALESCE(
                NULLIF(EXCLUDED.copyright_statement, ''),
                existing.copyright_statement
            ),
            copyright_year = COALESCE(
                NULLIF(EXCLUDED.copyright_year, ''),
                existing.copyright_year
            ),
            holder = COALESCE(
                NULLIF(EXCLUDED.holder, ''),
                existing.holder
            ),
            permissions_extras = CASE
                WHEN EXCLUDED.permissions_extras IS NULL
                THEN existing.permissions_extras
                WHEN existing.permissions_extras IS NULL
                  OR existing.permissions_extras = 'null'::jsonb
                THEN EXCLUDED.permissions_extras
                WHEN jsonb_typeof(existing.permissions_extras)
                    = 'object'
                  AND jsonb_typeof(EXCLUDED.permissions_extras)
                    = 'object'
                THEN existing.permissions_extras
                    || EXCLUDED.permissions_extras
                ELSE EXCLUDED.permissions_extras
            END,
            stored_files_json = COALESCE(
                EXCLUDED.stored_files_json,
                existing.stored_files_json
            ),
            self_uris_json = COALESCE(
                EXCLUDED.self_uris_json,
                existing.self_uris_json
            ),
            supplementary_json = COALESCE(
                EXCLUDED.supplementary_json,
                existing.supplementary_json
            ),
            updated_at = CURRENT_TIMESTAMP
    """.strip()


def build_upsert_pubmed_citations_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} (by_pmcid, pmcid, pmid, doi)
        SELECT %s, item.pmcid, item.pmid, item.doi
        FROM unnest(%s::bigint[], %s::bigint[], %s::text[])
            AS item(pmcid, pmid, doi)
        WHERE item.pmcid IS NOT NULL
           OR item.pmid IS NOT NULL
           OR item.doi IS NOT NULL
        ON CONFLICT DO NOTHING
    """.strip()


def build_update_pubmed_impact_metrics_sql(
    *,
    article_table_name: str,
    citation_table_name: str,
    damping_factor: float = 0.85,
    base_citation_score: float = 0.15,
) -> str:
    damping_factor_sql = f'{float(damping_factor):.6f}'
    base_citation_score_sql = f'{float(base_citation_score):.6f}'
    return f"""
        WITH target AS MATERIALIZED (
            SELECT
                pmcid,
                pmid,
                doi,
                publish_date,
                reference_count,
                citation_count,
                citation_score,
                impact_score,
                impact_meta
            FROM {article_table_name}
            ORDER BY updated_at ASC, pmcid ASC
            LIMIT 1
        ),
        outgoing_edges AS (
            SELECT cited_refs.ctid
            FROM target
            CROSS JOIN LATERAL (
                SELECT citation.ctid
                FROM {citation_table_name} AS citation
                WHERE citation.by_pmcid = target.pmcid
                  AND citation.pmcid IS NOT NULL
                UNION
                SELECT citation.ctid
                FROM {citation_table_name} AS citation
                WHERE citation.by_pmcid = target.pmcid
                  AND citation.pmid IS NOT NULL
                UNION
                SELECT citation.ctid
                FROM {citation_table_name} AS citation
                WHERE citation.by_pmcid = target.pmcid
                  AND citation.doi IS NOT NULL
            ) AS cited_refs
        ),
        outgoing AS (
            SELECT COUNT(*)::integer AS reference_count
            FROM outgoing_edges
        ),
        incoming_edges AS (
            SELECT citation.by_pmcid
            FROM target
            CROSS JOIN LATERAL (
                SELECT by_pmcid
                FROM {citation_table_name} AS citation
                WHERE citation.pmcid = target.pmcid
                UNION
                SELECT by_pmcid
                FROM {citation_table_name} AS citation
                WHERE target.pmid IS NOT NULL
                  AND citation.pmid = target.pmid
                UNION
                SELECT by_pmcid
                FROM {citation_table_name} AS citation
                WHERE target.doi IS NOT NULL
                  AND target.doi <> ''
                  AND citation.doi = target.doi
            ) AS citation
        ),
        incoming_sources AS (
            SELECT DISTINCT
                source.pmcid,
                source.reference_count,
                source.citation_score,
                source.publish_date
            FROM incoming_edges AS citation
            JOIN {article_table_name} AS source
              ON source.pmcid = citation.by_pmcid
        ),
        incoming AS (
            SELECT COUNT(DISTINCT citation.by_pmcid)::integer
                AS citation_count
            FROM incoming_edges AS citation
        ),
        counts AS (
            SELECT
                GREATEST(
                    target.reference_count,
                    outgoing.reference_count
                )::integer AS reference_count,
                GREATEST(
                    target.citation_count,
                    incoming.citation_count
                )::integer AS citation_count
            FROM target
            CROSS JOIN outgoing
            CROSS JOIN incoming
        ),
        article_age AS (
            SELECT GREATEST(
                (
                    CURRENT_DATE - (
                        make_date(
                            GREATEST(target.publish_date / 10000, 1),
                            LEAST(
                                GREATEST(
                                    (target.publish_date / 100) % 100,
                                    1
                                ),
                                12
                            ),
                            1
                        ) + (
                            LEAST(
                                GREATEST(target.publish_date % 100, 1),
                                28
                            ) - 1
                        )
                    )
                )::double precision / 365.25,
                1.0::double precision
            ) AS years
            FROM target
        ),
        graph_score AS (
            SELECT (
                {base_citation_score_sql}::double precision
                + {damping_factor_sql}::double precision * COALESCE(
                    SUM(
                        incoming_sources.citation_score::double precision
                        / GREATEST(
                            incoming_sources.reference_count,
                            1
                        )::double precision
                    ),
                    0.0::double precision
                )
            ) AS citation_score
            FROM incoming_sources
        ),
        metrics AS (
            SELECT
                counts.reference_count,
                counts.citation_count,
                (counts.citation_count::double precision / article_age.years)
                    AS citation_rate,
                graph_score.citation_score,
                (
                    LN(1.0::double precision + counts.citation_count)
                    + 0.25::double precision * LN(
                        1.0::double precision
                        + GREATEST(
                            graph_score.citation_score,
                            0.0::double precision
                        )
                    )
                    + 0.10::double precision * (
                        counts.citation_count::double precision
                        / article_age.years
                    )
                ) AS impact_score,
                article_age.years AS publication_age_years
            FROM counts
            CROSS JOIN article_age
            CROSS JOIN graph_score
        ),
        updated AS (
            UPDATE {article_table_name} AS article
            SET
                reference_count = metrics.reference_count,
                citation_count = metrics.citation_count,
                citation_score = metrics.citation_score::real,
                impact_score = metrics.impact_score::real,
                impact_meta = jsonb_build_object(
                    'formula_version', 1,
                    'citation_rate', metrics.citation_rate,
                    'publication_age_years',
                    metrics.publication_age_years,
                    'citation_score', metrics.citation_score,
                    'impact_score', metrics.impact_score,
                    'reference_count_source',
                    'pubmed_citation_graph',
                    'citation_count_source',
                    'pubmed_citation_graph'
                ),
                updated_at = CURRENT_TIMESTAMP
            FROM metrics
            WHERE article.pmcid = (SELECT pmcid FROM target)
            RETURNING
                article.pmcid,
                article.reference_count AS stored_reference_count,
                article.citation_count AS stored_citation_count,
                article.citation_score AS stored_citation_score,
                article.impact_score AS stored_impact_score,
                article.impact_meta AS stored_impact_meta
        )
        SELECT
            target.pmcid,
            target.reference_count AS previous_reference_count,
            target.citation_count AS previous_citation_count,
            target.citation_score AS previous_citation_score,
            target.impact_score AS previous_impact_score,
            outgoing.reference_count AS computed_reference_count,
            incoming.citation_count AS computed_citation_count,
            metrics.citation_score AS computed_citation_score,
            metrics.impact_score AS computed_impact_score,
            updated.stored_reference_count,
            updated.stored_citation_count,
            updated.stored_citation_score,
            updated.stored_impact_score,
            updated.stored_impact_meta,
            (
                updated.stored_reference_count
                    > target.reference_count
            ) AS reference_count_changed,
            (
                updated.stored_citation_count
                    > target.citation_count
            ) AS citation_count_changed,
            (
                updated.stored_citation_score
                    IS DISTINCT FROM target.citation_score
            ) AS citation_score_changed,
            (
                updated.stored_impact_score
                    IS DISTINCT FROM target.impact_score
            ) AS impact_score_changed
        FROM target
        CROSS JOIN outgoing
        CROSS JOIN incoming
        CROSS JOIN metrics
        JOIN updated ON updated.pmcid = target.pmcid
    """.strip()


def build_upsert_pubmed_journal_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name}
            (nlm_ta, title, issn_epub, issn_ppub, publisher_id)
        VALUES (%s::citext, %s, %s, %s, %s)
        ON CONFLICT (nlm_ta) DO UPDATE SET
            title = COALESCE(
                NULLIF(EXCLUDED.title, ''),
                {table_name}.title
            ),
            issn_epub = COALESCE(
                NULLIF(EXCLUDED.issn_epub, ''),
                {table_name}.issn_epub
            ),
            issn_ppub = COALESCE(
                NULLIF(EXCLUDED.issn_ppub, ''),
                {table_name}.issn_ppub
            ),
            publisher_id = COALESCE(
                NULLIF(EXCLUDED.publisher_id, ''),
                {table_name}.publisher_id
            )
        RETURNING nlm_ta::text AS nlm_ta
    """.strip()


def build_cleanup_sys_chunks_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        WITH latest_documents AS (
            SELECT
                document_id,
                MAX(updated_at) AS last_seen
            FROM {table_name}
            GROUP BY document_id
        ),
        expired_documents AS (
            SELECT document_id
            FROM latest_documents
            ORDER BY last_seen DESC, document_id DESC
            OFFSET %s
        ),
        deleted_chunks AS (
            DELETE FROM {table_name} AS chunk
            USING expired_documents AS expired
            WHERE chunk.document_id = expired.document_id
            RETURNING chunk.document_id
        )
        SELECT
            COALESCE(
                (SELECT COUNT(*) FROM latest_documents),
                0
            )::int AS total_documents,
            COALESCE(
                (SELECT COUNT(*) FROM expired_documents),
                0
            )::int AS deleted_documents,
            COALESCE(
                (SELECT COUNT(*) FROM deleted_chunks),
                0
            )::int AS deleted_chunks
    """.strip()


def build_cleanup_sys_cache_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        WITH total_entries AS (
            SELECT COUNT(*)::int AS total_entries
            FROM {table_name}
        ),
        expired_entries AS (
            SELECT id
            FROM {table_name}
            ORDER BY touched_at DESC, id DESC
            OFFSET %s
        ),
        deleted_entries AS (
            DELETE FROM {table_name} AS cache
            USING expired_entries AS expired
            WHERE cache.id = expired.id
            RETURNING cache.id
        )
        SELECT
            COALESCE(
                (SELECT total_entries FROM total_entries),
                0
            )::int AS total_entries,
            COALESCE(
                (SELECT COUNT(*) FROM deleted_entries),
                0
            )::int AS deleted_entries
    """.strip()


def build_reset_oai_progress_sql(
    *,
    table_name: str,
    worker_count: int,
) -> str:
    placeholders = ', '.join(['%s'] * max(int(worker_count), 0))
    return f"""
        DELETE FROM {table_name}
        WHERE worker IN ({placeholders})
    """.strip()


def build_upstream_gate_storage_statements(
    *,
    table_name: str,
) -> list[str]:
    return [
        f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            lock_key TEXT PRIMARY KEY,
            next_allowed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_acquired_at TIMESTAMPTZ NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_error_at TIMESTAMPTZ NULL,
            last_error_message TEXT NULL,
            last_owner TEXT NULL
        )
        """.strip(),
        f"""
        ALTER TABLE {table_name}
        ADD COLUMN IF NOT EXISTS last_owner TEXT NULL
        """.strip(),
    ]


def build_markdown_priority_queue_storage_statements(
    *,
    table_name: str,
) -> list[str]:
    return [
        f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            unified_id TEXT PRIMARY KEY,
            dataset TEXT NOT NULL,
            requested_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            priority INTEGER NOT NULL DEFAULT 0,
            CHECK (btrim(unified_id) <> ''),
            CHECK (btrim(dataset) <> ''),
            CHECK (priority >= 0)
        )
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_md_queue__dataset_priority_requested__idx
        ON {table_name} (dataset, priority, requested_at)
        """.strip(),
    ]


def build_github_repo_storage_statements(
    *,
    repo_table_name: str,
    document_table_name: str,
) -> list[str]:
    return [
        'CREATE EXTENSION IF NOT EXISTS pgcrypto',
        'CREATE EXTENSION IF NOT EXISTS vchord CASCADE',
        f"""
        CREATE TABLE IF NOT EXISTS {repo_table_name} (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            owner TEXT NOT NULL,
            repo TEXT NOT NULL,
            branch TEXT NOT NULL DEFAULT 'main',
            enabled BOOLEAN NOT NULL DEFAULT TRUE,
            include_globs TEXT[] NOT NULL DEFAULT ARRAY[
                '*.md',
                '*.markdown',
                '*.mdx'
            ]::TEXT[],
            exclude_globs TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
            last_seen_head_sha TEXT NULL,
            last_synced_head_sha TEXT NULL,
            last_checked_at TIMESTAMPTZ NULL,
            last_synced_at TIMESTAMPTZ NULL,
            last_error_at TIMESTAMPTZ NULL,
            last_error_message TEXT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (owner, repo, branch),
            CHECK (btrim(owner) <> ''),
            CHECK (btrim(repo) <> ''),
            CHECK (btrim(branch) <> '')
        )
        """.strip(),
        f"""
        CREATE TABLE IF NOT EXISTS {document_table_name} (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            repo_id UUID NOT NULL REFERENCES {repo_table_name}(id)
                ON DELETE CASCADE,
            path TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            content_preview TEXT NOT NULL DEFAULT '',
            content_hash TEXT NOT NULL,
            blob_sha TEXT NOT NULL,
            source_url TEXT NOT NULL,
            raw_url TEXT NOT NULL,
            commit_sha TEXT NOT NULL,
            active BOOLEAN NOT NULL DEFAULT TRUE,
            synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            vector rabitq8(256) NULL,
            UNIQUE (repo_id, path),
            CHECK (btrim(path) <> ''),
            CHECK (btrim(content_hash) <> ''),
            CHECK (btrim(blob_sha) <> ''),
            CHECK (btrim(source_url) <> ''),
            CHECK (btrim(raw_url) <> ''),
            CHECK (btrim(commit_sha) <> '')
        )
        """.strip(),
        f"""
        ALTER TABLE {document_table_name}
        ADD COLUMN IF NOT EXISTS content_preview TEXT NOT NULL DEFAULT ''
        """.strip(),
        f"""
        ALTER TABLE {document_table_name}
        DROP COLUMN IF EXISTS content_ref
        """.strip(),
        f"""
        ALTER TABLE {document_table_name}
        DROP COLUMN IF EXISTS content
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS data_github_repo__enabled_updated_at__idx
        ON {repo_table_name} (enabled, updated_at)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS data_github_doc__repo_id_active_path__idx
        ON {document_table_name} (repo_id, active, path)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS data_github_doc__active_updated_at__idx
        ON {document_table_name} (active, updated_at)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS data_github_doc__search__gin_idx
        ON {document_table_name}
        USING GIN (
            to_tsvector(
                'english',
                COALESCE(title, '') || ' ' || COALESCE(content_preview, '')
            )
        )
        WHERE (active = TRUE)
        """.strip(),
        f"""
        DROP INDEX IF EXISTS {table_name('data_github_doc__search_preview__gin_idx')}
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS data_github_doc__vector__vchord_idx
        ON {document_table_name}
        USING vchordrq (vector public.rabitq8_l2_ops)
        WITH (options='
            [build.internal]
            lists = [512]
            build_threads = 4
            spherical_centroids = false
        ', probes='128')
        WHERE (vector IS NOT NULL)
        """.strip(),
    ]


def build_worker_claim_storage_statements(
    *,
    table_name: str,
) -> list[str]:
    return [
        f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            task_key TEXT PRIMARY KEY,
            task_type TEXT NOT NULL,
            worker_id UUID NOT NULL,
            claimed_until TIMESTAMPTZ NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (btrim(task_key) <> ''),
            CHECK (btrim(task_type) <> '')
        )
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_worker_claims__type_until__idx
        ON {table_name} (task_type, claimed_until)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_worker_claims__claimed_until__idx
        ON {table_name} (claimed_until)
        """.strip(),
    ]


def build_try_claim_worker_task_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} AS claims (
            task_key,
            task_type,
            worker_id,
            claimed_until
        )
        VALUES (
            %s,
            %s,
            %s::uuid,
            CURRENT_TIMESTAMP + (%s * interval '1 second')
        )
        ON CONFLICT (task_key) DO UPDATE
        SET task_type = EXCLUDED.task_type,
            worker_id = EXCLUDED.worker_id,
            claimed_until = EXCLUDED.claimed_until,
            updated_at = CURRENT_TIMESTAMP
        WHERE claims.claimed_until <= CURRENT_TIMESTAMP
           OR claims.worker_id = EXCLUDED.worker_id
        RETURNING task_key
    """.strip()


def build_release_worker_claim_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        DELETE FROM {table_name}
        WHERE task_key = %s
          AND worker_id = %s::uuid
    """.strip()


def build_claim_preprocess_item_sql(
    *,
    item_table_name: str,
    claim_table_name: str,
    pk_field: str,
) -> str:
    task_key_expr = f"(%s || ':' || item.{pk_field}::text)"
    return f"""
        WITH candidate AS MATERIALIZED (
            SELECT
                item.{pk_field} AS id,
                item.title,
                item.abstract,
                item.introduction,
                {task_key_expr} AS claim_key
            FROM {item_table_name} AS item
            WHERE item.vector IS NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM {claim_table_name} AS active_claim
                  WHERE active_claim.task_key = {task_key_expr}
                    AND active_claim.claimed_until > CURRENT_TIMESTAMP
              )
            ORDER BY item.updated_at ASC, item.{pk_field} ASC
            LIMIT 1
        ),
        claimed AS (
            INSERT INTO {claim_table_name} AS claims (
                task_key,
                task_type,
                worker_id,
                claimed_until
            )
            SELECT
                candidate.claim_key,
                %s,
                %s::uuid,
                CURRENT_TIMESTAMP + (%s * interval '1 second')
            FROM candidate
            ON CONFLICT (task_key) DO UPDATE
            SET task_type = EXCLUDED.task_type,
                worker_id = EXCLUDED.worker_id,
                claimed_until = EXCLUDED.claimed_until,
                updated_at = CURRENT_TIMESTAMP
            WHERE claims.claimed_until <= CURRENT_TIMESTAMP
               OR claims.worker_id = EXCLUDED.worker_id
            RETURNING task_key
        )
        SELECT
            candidate.id,
            candidate.title,
            candidate.abstract,
            candidate.introduction,
            candidate.claim_key
        FROM candidate
        JOIN claimed ON claimed.task_key = candidate.claim_key
    """.strip()


def build_claim_github_document_preprocess_sql(
    *,
    item_table_name: str,
    claim_table_name: str,
) -> str:
    task_key_expr = "(%s || ':' || item.id::text)"
    repo_table_name = table_name('data_github_repo')
    return f"""
        WITH candidate AS MATERIALIZED (
            SELECT
                item.id::text AS id,
                item.path,
                repo.owner,
                repo.repo,
                repo.branch,
                item.title,
                item.content_preview,
                item.content_hash,
                item.commit_sha,
                item.vector IS NULL AS needs_vector,
                {task_key_expr} AS claim_key
            FROM {item_table_name} AS item
            INNER JOIN {repo_table_name} AS repo
              ON repo.id = item.repo_id
            WHERE item.active = TRUE
              AND item.vector IS NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM {claim_table_name} AS active_claim
                  WHERE active_claim.task_key = {task_key_expr}
                    AND active_claim.claimed_until > CURRENT_TIMESTAMP
              )
            ORDER BY item.updated_at ASC, item.path ASC, item.id ASC
            LIMIT 1
        ),
        claimed AS (
            INSERT INTO {claim_table_name} AS claims (
                task_key,
                task_type,
                worker_id,
                claimed_until
            )
            SELECT
                candidate.claim_key,
                %s,
                %s::uuid,
                CURRENT_TIMESTAMP + (%s * interval '1 second')
            FROM candidate
            ON CONFLICT (task_key) DO UPDATE
            SET task_type = EXCLUDED.task_type,
                worker_id = EXCLUDED.worker_id,
                claimed_until = EXCLUDED.claimed_until,
                updated_at = CURRENT_TIMESTAMP
            WHERE claims.claimed_until <= CURRENT_TIMESTAMP
               OR claims.worker_id = EXCLUDED.worker_id
            RETURNING task_key
        )
        SELECT
            candidate.id,
            candidate.path,
            candidate.owner,
            candidate.repo,
            candidate.branch,
            candidate.title,
            candidate.content_preview,
            candidate.content_hash,
            candidate.commit_sha,
            candidate.needs_vector,
            candidate.claim_key
        FROM candidate
        JOIN claimed ON claimed.task_key = candidate.claim_key
    """.strip()


def build_claim_markdown_backfill_item_sql(
    *,
    item_table_name: str,
    claim_table_name: str,
    pk_field: str,
) -> str:
    task_key_expr = f"(%s || ':' || item.{pk_field}::text)"
    return f"""
        WITH candidate AS MATERIALIZED (
            SELECT
                item.{pk_field} AS id,
                {task_key_expr} AS claim_key
            FROM {item_table_name} AS item
            WHERE NOT EXISTS (
                SELECT 1
                FROM {claim_table_name} AS active_claim
                WHERE active_claim.task_key = {task_key_expr}
                  AND active_claim.claimed_until > CURRENT_TIMESTAMP
            )
            ORDER BY item.updated_at ASC, item.{pk_field} ASC
            LIMIT 1
        ),
        claimed AS (
            INSERT INTO {claim_table_name} AS claims (
                task_key,
                task_type,
                worker_id,
                claimed_until
            )
            SELECT
                candidate.claim_key,
                %s,
                %s::uuid,
                CURRENT_TIMESTAMP + (%s * interval '1 second')
            FROM candidate
            ON CONFLICT (task_key) DO UPDATE
            SET task_type = EXCLUDED.task_type,
                worker_id = EXCLUDED.worker_id,
                claimed_until = EXCLUDED.claimed_until,
                updated_at = CURRENT_TIMESTAMP
            WHERE claims.claimed_until <= CURRENT_TIMESTAMP
               OR claims.worker_id = EXCLUDED.worker_id
            RETURNING task_key
        )
        SELECT candidate.id, candidate.claim_key
        FROM candidate
        JOIN claimed ON claimed.task_key = candidate.claim_key
    """.strip()


def build_claim_markdown_priority_queue_item_sql(
    *,
    queue_table_name: str,
    claim_table_name: str,
) -> str:
    task_key_expr = "(%s || ':' || queue.unified_id)"
    return f"""
        WITH candidate AS MATERIALIZED (
            SELECT
                queue.unified_id,
                queue.dataset,
                queue.priority,
                queue.requested_at,
                {task_key_expr} AS claim_key
            FROM {queue_table_name} AS queue
            WHERE queue.dataset = %s
              AND NOT EXISTS (
                  SELECT 1
                  FROM {claim_table_name} AS active_claim
                  WHERE active_claim.task_key = {task_key_expr}
                    AND active_claim.claimed_until > CURRENT_TIMESTAMP
              )
            ORDER BY
                queue.priority ASC,
                queue.requested_at ASC,
                queue.unified_id ASC
            LIMIT 1
        ),
        claimed AS (
            INSERT INTO {claim_table_name} AS claims (
                task_key,
                task_type,
                worker_id,
                claimed_until
            )
            SELECT
                candidate.claim_key,
                %s,
                %s::uuid,
                CURRENT_TIMESTAMP + (%s * interval '1 second')
            FROM candidate
            ON CONFLICT (task_key) DO UPDATE
            SET task_type = EXCLUDED.task_type,
                worker_id = EXCLUDED.worker_id,
                claimed_until = EXCLUDED.claimed_until,
                updated_at = CURRENT_TIMESTAMP
            WHERE claims.claimed_until <= CURRENT_TIMESTAMP
               OR claims.worker_id = EXCLUDED.worker_id
            RETURNING task_key
        )
        SELECT
            candidate.unified_id,
            candidate.dataset,
            candidate.priority,
            candidate.requested_at,
            candidate.claim_key
        FROM candidate
        JOIN claimed ON claimed.task_key = candidate.claim_key
    """.strip()


def build_upsert_markdown_priority_queue_sql(
    *,
    table_name: str,
    item_count: int,
) -> str:
    placeholders = ', '.join(
        ['(%s, %s, %s)'] * max(int(item_count), 0)
    )
    return f"""
        INSERT INTO {table_name} AS queue (
            unified_id,
            dataset,
            priority
        )
        VALUES {placeholders}
        ON CONFLICT (unified_id) DO UPDATE
        SET priority = LEAST(queue.priority, EXCLUDED.priority)
        WHERE EXCLUDED.priority < queue.priority
    """.strip()


def build_delete_markdown_priority_queue_item_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        DELETE FROM {table_name}
        WHERE unified_id = %s
    """.strip()


def build_try_acquire_upstream_start_slot_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} AS locks (
            lock_key,
            next_allowed_at,
            last_acquired_at,
            updated_at,
            last_owner
        )
        VALUES (
            %s,
            CURRENT_TIMESTAMP + (%s * interval '1 second'),
            CURRENT_TIMESTAMP,
            CURRENT_TIMESTAMP,
            %s
        )
        ON CONFLICT (lock_key) DO UPDATE
        SET next_allowed_at = CURRENT_TIMESTAMP
            + (%s * interval '1 second'),
            last_acquired_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP,
            last_owner = EXCLUDED.last_owner
        WHERE locks.next_allowed_at <= CURRENT_TIMESTAMP
        RETURNING next_allowed_at
    """.strip()


def build_get_upstream_next_allowed_at_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        SELECT next_allowed_at
        FROM {table_name}
        WHERE lock_key = %s
    """.strip()


def build_note_upstream_error_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} (
            lock_key,
            updated_at,
            last_error_at,
            last_error_message,
            last_owner
        )
        VALUES (
            %s,
            CURRENT_TIMESTAMP,
            CURRENT_TIMESTAMP,
            %s,
            %s
        )
        ON CONFLICT (lock_key) DO UPDATE
        SET updated_at = CURRENT_TIMESTAMP,
            last_error_at = CURRENT_TIMESTAMP,
            last_error_message = EXCLUDED.last_error_message,
            last_owner = EXCLUDED.last_owner
    """.strip()


def build_delay_upstream_start_slot_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} (
            lock_key,
            next_allowed_at,
            updated_at,
            last_error_at,
            last_error_message,
            last_owner
        )
        VALUES (
            %s,
            CURRENT_TIMESTAMP + (%s * interval '1 second'),
            CURRENT_TIMESTAMP,
            CURRENT_TIMESTAMP,
            %s,
            %s
        )
        ON CONFLICT (lock_key) DO UPDATE
        SET next_allowed_at = GREATEST(
                {table_name}.next_allowed_at,
                EXCLUDED.next_allowed_at
            ),
            updated_at = CURRENT_TIMESTAMP,
            last_error_at = CURRENT_TIMESTAMP,
            last_error_message = EXCLUDED.last_error_message,
            last_owner = EXCLUDED.last_owner
    """.strip()


def build_oai_progress_storage_statements(
    *,
    table_name: str,
) -> list[str]:
    return [
        f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            worker TEXT PRIMARY KEY,
            cursor_date DATE NOT NULL,
            resumption_token TEXT NULL,
            completed BOOLEAN NOT NULL DEFAULT FALSE,
            last_attempt_at TIMESTAMPTZ NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (
                resumption_token IS NULL
                OR btrim(resumption_token) <> ''
            )
        )
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_oai__completed__idx
        ON {table_name} (completed)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_oai__cursor_date__idx
        ON {table_name} (cursor_date)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_oai__last_attempt_at__idx
        ON {table_name} (last_attempt_at)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_oai__updated_at__idx
        ON {table_name} (updated_at)
        """.strip(),
    ]


def build_load_oai_task_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        SELECT cursor_date, resumption_token, completed
        FROM {table_name}
        WHERE worker = %s
        LIMIT 1
    """.strip()


def build_record_oai_attempt_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} (
            worker,
            cursor_date,
            resumption_token,
            completed,
            last_attempt_at,
            updated_at
        )
        VALUES (%s, %s, NULLIF(%s, ''), FALSE, CURRENT_TIMESTAMP,
            CURRENT_TIMESTAMP)
        ON CONFLICT (worker) DO UPDATE
        SET cursor_date = EXCLUDED.cursor_date,
            resumption_token = EXCLUDED.resumption_token,
            completed = FALSE,
            last_attempt_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
    """.strip()


def build_save_oai_resumption_token_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} (
            worker,
            cursor_date,
            resumption_token,
            completed,
            last_attempt_at,
            updated_at
        )
        VALUES (%s, %s, %s, FALSE, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        ON CONFLICT (worker) DO UPDATE
        SET cursor_date = EXCLUDED.cursor_date,
            resumption_token = EXCLUDED.resumption_token,
            completed = FALSE,
            last_attempt_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
    """.strip()


def build_mark_oai_completed_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} (
            worker,
            cursor_date,
            resumption_token,
            completed,
            last_attempt_at,
            updated_at
        )
        VALUES (%s, %s, NULL, TRUE, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        ON CONFLICT (worker) DO UPDATE
        SET cursor_date = EXCLUDED.cursor_date,
            resumption_token = NULL,
            completed = TRUE,
            last_attempt_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
    """.strip()


def build_sys_chunks_storage_statements(
    *,
    table_name: str,
) -> list[str]:
    return [
        'CREATE EXTENSION IF NOT EXISTS vchord CASCADE',
        f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            document_id TEXT NOT NULL,
            chunk_id INTEGER NOT NULL,
            content_hash TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """.strip(),
        f"""
        ALTER TABLE {table_name}
        ADD COLUMN IF NOT EXISTS content_hash TEXT NOT NULL DEFAULT ''
        """.strip(),
        f"""
        ALTER TABLE {table_name}
        ADD COLUMN IF NOT EXISTS vector rabitq8(256)
        """.strip(),
        f"""
        DELETE FROM {table_name}
        WHERE vector IS NULL
        """.strip(),
        f"""
        ALTER TABLE {table_name}
        ALTER COLUMN vector SET NOT NULL
        """.strip(),
        f"""
        CREATE UNIQUE INDEX IF NOT EXISTS
            sys_chunks__document_id_chunk_id__uidx
        ON {table_name} (document_id, chunk_id)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_chunks__document_id__idx
        ON {table_name} (document_id)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_chunks__document_id_content_hash__idx
        ON {table_name} (document_id, content_hash)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_chunks__chunk_id__idx
        ON {table_name} (chunk_id)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_chunks__updated_at__idx
        ON {table_name} (updated_at)
        """.strip(),
    ]


def build_get_chunk_readiness_stats_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        SELECT
            COUNT(*)::int AS total_count,
            COUNT(*) FILTER (
                WHERE (%s IS NULL OR content_hash = %s)
            )::int AS matching_count
        FROM {table_name}
        WHERE document_id = %s
    """.strip()


def build_upsert_document_chunk_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} (
            document_id,
            chunk_id,
            content_hash,
            content,
            vector
        )
        VALUES (%s, %s, %s, %s, quantize_to_rabitq8(%s::vector))
        ON CONFLICT (document_id, chunk_id)
        DO UPDATE SET
            content_hash = EXCLUDED.content_hash,
            content = EXCLUDED.content,
            vector = EXCLUDED.vector,
            updated_at = NOW()
    """.strip()


def build_delete_stale_document_chunks_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        DELETE FROM {table_name}
        WHERE document_id = %s
          AND chunk_id >= %s
    """.strip()


def build_hamster_run_storage_statements(
    *,
    table_name: str,
) -> list[str]:
    return [
        f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            worker TEXT NOT NULL,
            dataset TEXT NOT NULL,
            active BOOLEAN NOT NULL DEFAULT TRUE,
            stats jsonb NULL,
            operations jsonb NULL,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (btrim(worker) <> ''),
            CHECK (btrim(dataset) <> '')
        )
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_hamster_runs__dataset_recorded_at__idx
        ON {table_name} (dataset, recorded_at DESC)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS sys_hamster_runs__worker_recorded_at__idx
        ON {table_name} (worker, recorded_at DESC)
        """.strip(),
    ]


def build_insert_hamster_run_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} (
            worker,
            dataset,
            active,
            stats,
            operations
        )
        VALUES (%s, %s, %s, %s::jsonb, %s::jsonb)
    """.strip()


def build_cleanup_hamster_runs_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        WITH deleted AS (
            DELETE FROM {table_name}
            WHERE recorded_at < CURRENT_TIMESTAMP - (%s * interval '1 day')
            RETURNING 1
        )
        SELECT
            COALESCE((SELECT COUNT(*) FROM {table_name}), 0)::int AS total_entries,
            COALESCE((SELECT COUNT(*) FROM deleted), 0)::int AS deleted_entries
    """.strip()


def build_session_schema_statements(
    *,
    session_table: str,
    history_table: str,
) -> dict[str, Any]:
    return {
        'extension': 'CREATE EXTENSION IF NOT EXISTS citext',
        'tables': [
            f"""
            CREATE TABLE IF NOT EXISTS {session_table} (
                id BIGSERIAL PRIMARY KEY,
                session_id UUID NOT NULL UNIQUE,
                topic public.citext NOT NULL,
                token INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT agent_sessions_topic_length_check
                    CHECK (char_length(topic::text) <= 140)
            )
            """.strip(),
            f"""
            CREATE TABLE IF NOT EXISTS {history_table} (
                id BIGSERIAL PRIMARY KEY,
                session_id UUID NOT NULL,
                user_message TEXT NOT NULL,
                agent_message TEXT NOT NULL,
                token INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT agent_history_session_id_fkey
                    FOREIGN KEY (session_id)
                    REFERENCES {session_table} (session_id)
                    ON DELETE CASCADE
            )
            """.strip(),
        ],
        'triggers': [
            """
            CREATE OR REPLACE FUNCTION commons.touch_agent_sessions_updated_at()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                NEW.updated_at := clock_timestamp();
                RETURN NEW;
            END;
            $$
            """.strip(),
            f"""
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1
                    FROM pg_trigger
                    WHERE tgname = 'trig_touch_agent_sessions'
                      AND tgrelid = '{session_table}'::regclass
                      AND NOT tgisinternal
                ) THEN
                    CREATE TRIGGER trig_touch_agent_sessions
                    BEFORE UPDATE ON {session_table}
                    FOR EACH ROW
                    EXECUTE FUNCTION commons.touch_agent_sessions_updated_at();
                END IF;
            EXCEPTION
                WHEN duplicate_object THEN
                    NULL;
            END;
            $$;
            """.strip(),
        ],
        'indexes': [
            'CREATE INDEX IF NOT EXISTS agent_sessions__session_id__idx '
            f'ON {session_table} (session_id)',
            'CREATE INDEX IF NOT EXISTS agent_sessions__created_at__idx '
            f'ON {session_table} (created_at)',
            'CREATE INDEX IF NOT EXISTS agent_sessions__updated_at__idx '
            f'ON {session_table} (updated_at)',
            'CREATE INDEX IF NOT EXISTS agent_sessions__topic__idx '
            f'ON {session_table} (topic)',
            'CREATE INDEX IF NOT EXISTS agent_history__session_id__idx '
            f'ON {history_table} (session_id)',
            'CREATE INDEX IF NOT EXISTS agent_history__created_at__idx '
            f'ON {history_table} (created_at)',
            'CREATE INDEX IF NOT EXISTS agent_history__token__idx '
            f'ON {history_table} (token)',
        ],
    }


def build_create_session_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} (
            session_id,
            topic,
            token
        )
        VALUES (%s, %s, 0)
        RETURNING id, session_id, topic, token, created_at, updated_at
    """.strip()


def build_update_session_sql(
    *,
    table_name: str,
    update_fields: Sequence[str],
) -> str:
    return f"""
        UPDATE {table_name}
        SET {', '.join(update_fields)}
        WHERE session_id = %s
        RETURNING id, session_id, topic, token, created_at, updated_at
    """.strip()


def build_get_session_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        SELECT id, session_id, topic, token, created_at, updated_at
        FROM {table_name}
        WHERE session_id = %s
    """.strip()


def build_update_session_tokens_sql(
    *,
    session_table: str,
    history_table: str,
) -> str:
    return f"""
        UPDATE {session_table}
        SET token = (
            SELECT COALESCE(SUM(token), 0)
            FROM {history_table}
            WHERE session_id = %s
        )
        WHERE session_id = %s
    """.strip()


def build_add_chat_history_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} (
            session_id,
            user_message,
            agent_message,
            token
        )
        VALUES (%s, %s, %s, %s)
        RETURNING id, session_id, user_message, agent_message, token, created_at
    """.strip()


def build_get_chat_history_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        SELECT id, session_id, user_message, agent_message, token, created_at
        FROM (
            SELECT id, session_id, user_message, agent_message, token, created_at
            FROM {table_name}
            WHERE session_id = %s
            ORDER BY created_at DESC
            LIMIT %s
        ) AS recent_records
        ORDER BY created_at ASC
    """.strip()


def build_usage_storage_statements(
    *,
    usage_table: str,
    limits_table: str,
) -> list[str]:
    return [
        'CREATE SCHEMA IF NOT EXISTS commons',
        f"""
        CREATE TABLE IF NOT EXISTS {usage_table} (
            user_sub text NOT NULL,
            period_start date NOT NULL,
            search_requests integer NOT NULL DEFAULT 0,
            search_tokens bigint NOT NULL DEFAULT 0,
            a2a_messages integer NOT NULL DEFAULT 0,
            a2a_tokens bigint NOT NULL DEFAULT 0,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (user_sub, period_start),
            CONSTRAINT user_usage_search_requests_nonnegative
                CHECK (search_requests >= 0),
            CONSTRAINT user_usage_search_tokens_nonnegative
                CHECK (search_tokens >= 0),
            CONSTRAINT user_usage_a2a_messages_nonnegative
                CHECK (a2a_messages >= 0),
            CONSTRAINT user_usage_a2a_tokens_nonnegative
                CHECK (a2a_tokens >= 0)
        )
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS user_usage__period_start__idx
        ON {usage_table} (period_start)
        """.strip(),
        f"""
        CREATE TABLE IF NOT EXISTS {limits_table} (
            user_sub text PRIMARY KEY,
            plan_code text NOT NULL DEFAULT 'free',
            search_request_limit integer,
            search_token_limit bigint,
            a2a_message_limit integer,
            a2a_token_limit bigint,
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT user_usage_limits_search_request_limit_positive
                CHECK (
                    search_request_limit IS NULL
                    OR search_request_limit >= 0
                ),
            CONSTRAINT user_usage_limits_search_token_limit_positive
                CHECK (
                    search_token_limit IS NULL
                    OR search_token_limit >= 0
                ),
            CONSTRAINT user_usage_limits_a2a_message_limit_positive
                CHECK (
                    a2a_message_limit IS NULL
                    OR a2a_message_limit >= 0
                ),
            CONSTRAINT user_usage_limits_a2a_token_limit_positive
                CHECK (
                    a2a_token_limit IS NULL
                    OR a2a_token_limit >= 0
                )
        )
        """.strip(),
        """
        CREATE OR REPLACE FUNCTION commons.touch_user_usage_updated_at()
        RETURNS TRIGGER AS $$
        BEGIN
            NEW.updated_at := now();
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """.strip(),
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_trigger
                WHERE tgname = 'trig_touch_user_usage'
                  AND tgrelid = '{usage_table}'::regclass
                  AND NOT tgisinternal
            ) THEN
                CREATE TRIGGER trig_touch_user_usage
                BEFORE UPDATE ON {usage_table}
                FOR EACH ROW
                EXECUTE FUNCTION commons.touch_user_usage_updated_at();
            END IF;
        END $$;
        """.strip(),
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_trigger
                WHERE tgname = 'trig_touch_user_usage_limits'
                  AND tgrelid = '{limits_table}'::regclass
                  AND NOT tgisinternal
            ) THEN
                CREATE TRIGGER trig_touch_user_usage_limits
                BEFORE UPDATE ON {limits_table}
                FOR EACH ROW
                EXECUTE FUNCTION commons.touch_user_usage_updated_at();
            END IF;
        END $$;
        """.strip(),
    ]


def build_get_usage_plan_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        SELECT search_request_limit, search_token_limit, a2a_message_limit, a2a_token_limit
        FROM {table_name}
        WHERE user_sub = %s
    """.strip()


def build_fetch_usage_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        SELECT search_requests, search_tokens, a2a_messages, a2a_tokens
        FROM {table_name}
        WHERE user_sub = %s AND period_start = %s
    """.strip()


def build_increment_usage_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} AS usage (
            user_sub,
            period_start,
            search_requests,
            search_tokens,
            a2a_messages,
            a2a_tokens
        )
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (user_sub, period_start) DO UPDATE
        SET
            search_requests = usage.search_requests + EXCLUDED.search_requests,
            search_tokens = usage.search_tokens + EXCLUDED.search_tokens,
            a2a_messages = usage.a2a_messages + EXCLUDED.a2a_messages,
            a2a_tokens = usage.a2a_tokens + EXCLUDED.a2a_tokens
        RETURNING search_requests, search_tokens, a2a_messages, a2a_tokens
    """.strip()


def build_api_key_storage_statements(
    *,
    table_name: str,
) -> list[str]:
    return [
        'CREATE EXTENSION IF NOT EXISTS pgcrypto',
        'CREATE SCHEMA IF NOT EXISTS commons',
        f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            user_sub text NOT NULL,
            key_prefix varchar(32) NOT NULL,
            key_hash text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            last_used_at timestamptz,
            revoked_at timestamptz,
            CONSTRAINT user_keys_key_prefix_key UNIQUE (key_prefix),
            CONSTRAINT user_keys_revoked_after_created
                CHECK (revoked_at IS NULL OR revoked_at >= created_at)
        )
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS user_keys__user_sub__idx
        ON {table_name} (user_sub)
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS user_keys__active__idx
        ON {table_name} (user_sub)
        WHERE revoked_at IS NULL
        """.strip(),
        f"""
        CREATE INDEX IF NOT EXISTS user_keys__key_prefix__idx
        ON {table_name} (key_prefix)
        """.strip(),
    ]


def build_insert_api_key_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        INSERT INTO {table_name} (user_sub, key_prefix, key_hash)
        VALUES (%s, %s, %s)
        RETURNING id::text, user_sub, key_prefix, key_hash, created_at, last_used_at, revoked_at
    """.strip()


def build_list_api_keys_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        SELECT id::text, user_sub, key_prefix, key_hash, created_at, last_used_at, revoked_at
        FROM {table_name}
        WHERE user_sub = %s
        ORDER BY created_at DESC
    """.strip()


def build_revoke_api_key_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        UPDATE {table_name}
        SET revoked_at = now()
        WHERE id = %s AND user_sub = %s AND revoked_at IS NULL
        RETURNING id::text, user_sub, key_prefix, key_hash, created_at, last_used_at, revoked_at
    """.strip()


def build_get_active_api_key_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        SELECT id::text, user_sub, key_prefix, key_hash, created_at, last_used_at, revoked_at
        FROM {table_name}
        WHERE key_prefix = %s AND revoked_at IS NULL
        LIMIT 1
    """.strip()


def build_touch_api_key_last_used_sql(
    *,
    table_name: str,
) -> str:
    return f"""
        UPDATE {table_name}
        SET last_used_at = now()
        WHERE id = %s
    """.strip()


def build_resolve_policy_doc_id_sql(
    *,
    doc_table: str,
) -> str:
    return f"""
        SELECT id::text AS doc_id
        FROM {doc_table}
        WHERE id = %s::uuid
        LIMIT 1
    """.strip()


def build_fetch_policy_document_sql(
    *,
    doc_table: str,
    jurisdiction_table: str,
    issuing_body_table: str,
    chunk_table: str,
    chunk_doc_id_column: str,
    source_table: str,
    published_at_sql: str,
    include_text_content: bool,
) -> str:
    text_content_select = (
        'd.text_content' if include_text_content
        else 'NULL::text AS text_content'
    )
    return f"""
        SELECT d.id::text AS doc_id,
               d.title AS doc_title,
               d.instrument::text AS instrument,
               d.binding::text AS bindingness,
               d.binding_scope::text AS binding_scope,
               d.canonical_citation,
               d.canonical_key,
               j.code AS jurisdiction_code,
               j.name AS jurisdiction_name,
               ib.id::text AS issuing_body_id,
               ib.name AS issuing_body,
               d.status::text AS doc_status,
               d.kind::text AS version_kind,
               d.authored_at,
               d.publish_date,
               {published_at_sql} AS published_at,
               d.effective_from,
               d.effective_to,
               d.as_of_date,
               fc.chunk_id,
               fc.source_slug,
               fc.content AS chunk_content,
               fc.content_chars,
               src.homepage_url AS source_homepage,
               {text_content_select}
        FROM {doc_table} AS d
        LEFT JOIN {jurisdiction_table} AS j ON j.id = d.jurisdiction_id
        LEFT JOIN {issuing_body_table} AS ib ON ib.id = d.issuing_body_id
        LEFT JOIN LATERAL (
            SELECT c.id::text AS chunk_id,
                   c.source_slug,
                   c.content,
                   COALESCE(c.content_chars, length(c.content)) AS content_chars
            FROM {chunk_table} AS c
            WHERE c.{chunk_doc_id_column} = d.id
            ORDER BY c.ordinal
            LIMIT 1
        ) AS fc ON TRUE
        LEFT JOIN {source_table} AS src ON src.slug = fc.source_slug
        WHERE d.id = %s::uuid
        LIMIT 1
    """.strip()


def build_fetch_policy_chunks_sql(
    *,
    chunk_table: str,
    chunk_doc_id_column: str,
    limit: Optional[int] = None,
) -> str:
    sql = f"""
        SELECT c.id::text AS chunk_id,
               c.ordinal,
               c.char_start,
               c.char_end,
               c.content,
               c.source_slug,
               COALESCE(c.content_chars, length(c.content)) AS content_chars
        FROM {chunk_table} AS c
        WHERE c.{chunk_doc_id_column} = %s::uuid
        ORDER BY c.ordinal
    """.strip()
    if limit and limit > 0:
        sql += '\nLIMIT %s'
    return sql


def build_policy_knowledge_cutoff_sql(
    *,
    doc_table: str,
    published_at_sql: str,
) -> str:
    return f"""
        SELECT MAX(
            coalesce(
                as_of_date,
                effective_from,
                {published_at_sql},
                authored_at
            )
        ) AS cutoff
        FROM {doc_table}
    """.strip()


def build_update_document_intro_sql(
    *,
    table_name: str,
    id_column: str,
) -> str:
    return f"""
        UPDATE {table_name}
        SET introduction = COALESCE(NULLIF(%s, ''), introduction),
            updated_at = CURRENT_TIMESTAMP
        WHERE {id_column} = %s
    """.strip()


def build_update_document_vector_sql(
    *,
    table_name: str,
    id_column: str,
) -> str:
    return f"""
        UPDATE {table_name}
        SET vector = quantize_to_rabitq8(%s::vector),
            updated_at = CURRENT_TIMESTAMP
        WHERE {id_column} = %s
    """.strip()


def _build_hybrid_query_text(keywords: Sequence[str]) -> str:
    return ' '.join(normalize_keywords(keywords))


def build_arxiv_filter_sql(
    *,
    categories: list[str],
    organizations: list[str],
    date_range_start: int,
    date_range_end: int,
    min_date_range: int,
    max_date_range: int,
    article_alias: str = 'arxiv',
) -> tuple[str, list[Any]]:
    filters: list[str] = []
    values: list[Any] = []
    if (
        date_range_start != min_date_range
        or date_range_end != max_date_range
    ):
        filters.append(f'{article_alias}.publish_date BETWEEN %s AND %s')
        values.extend([date_range_start, date_range_end])
    if categories:
        filters.append(f'cardinality({article_alias}.categories) > 0')
        filters.append(
            'commons.text_array_to_search_text('
            f'{article_alias}.categories) ILIKE ANY(%s::text[])'
        )
        values.append([f'%{category}%' for category in categories])
    if organizations:
        filters.append(
            '(' + ' OR '.join(
                f'{article_alias}.organizations ILIKE %s'
                for _ in organizations
            ) + ')'
        )
        values.extend([f'%{value}%' for value in organizations if value])
    return ' AND '.join(filters), values


def _build_arxiv_publish_date_sql(publish_date_expr: str) -> str:
    padded = f"LPAD({publish_date_expr}::text, 8, '0')"
    parsed = f"TO_DATE({padded}, 'YYYYMMDD')"
    return f"""CASE
        WHEN {publish_date_expr} IS NULL OR {publish_date_expr} <= 0
            THEN NULL::date
        WHEN TO_CHAR({parsed}, 'YYYYMMDD') = {padded}
            THEN {parsed}
        ELSE NULL::date
    END"""


def _build_arxiv_recency_score_sql(
    publish_date_expr: str,
    *,
    window_days: int,
) -> str:
    return hybrid_linear_recency_score_sql(
        _build_arxiv_publish_date_sql(publish_date_expr),
        window_days=window_days,
    )


def build_hybrid_search_arxiv_sql(
    *,
    table_name: str,
    vector_column: str,
    bm25_index_name: str,
    bm25_fields: list[str],
    bm25_field_weights: list[float],
    vector_candidate_k: int,
    bm25_candidate_k: int,
    hybrid_vector_component_sql: str,
    hybrid_bm25_component_sql: str,
    vector_only_sim_sql: str,
    vector_only_component_sql: str,
    semantic_score_max: float,
    semantic_weight: float,
    recency_weight: float,
    recency_window_days: int,
    vector: Optional[str],
    keywords: Sequence[str],
    categories: list[str],
    organizations: list[str],
    date_range_start: int,
    date_range_end: int,
    min_date_range: int,
    max_date_range: int,
    final_k: int,
) -> tuple[str, tuple[Any, ...]]:
    filter_sql, filter_values = build_arxiv_filter_sql(
        categories=categories,
        organizations=organizations,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        min_date_range=min_date_range,
        max_date_range=max_date_range,
    )
    filter_clause = f'WHERE {filter_sql}' if filter_sql else ''
    query_text = _build_hybrid_query_text(keywords)
    has_vector = bool(vector)
    has_bm25 = bool(query_text)
    limit = max(int(final_k or 0), 1)
    vector_limit = max(int(vector_candidate_k or 0), limit)
    filter_candidate_limit = max(
        vector_limit,
        int(bm25_candidate_k or 0),
        limit,
    )
    filter_candidates_sql = ''
    filter_candidates_union_sql = ''
    if filter_sql:
        filter_candidates_sql = f""",
        filter_candidates AS MATERIALIZED (
            SELECT arxiv.id
            FROM {table_name} AS arxiv
            WHERE {filter_sql}
            ORDER BY arxiv.publish_date DESC NULLS LAST,
                arxiv.citation_count DESC NULLS LAST,
                arxiv.id DESC
            LIMIT {filter_candidate_limit}
        )"""
        filter_candidates_union_sql = """
            UNION
            SELECT id FROM filter_candidates"""
    filter_candidate_values = tuple(filter_values) if filter_sql else ()
    filtered_values = tuple(filter_values)

    if has_vector and has_bm25:
        sql = f"""WITH params AS (
            SELECT
                %s::text AS bm25_query,
                %s::text[] AS field_names,
                %s::real[] AS field_weights,
                %s::int4 AS vector_candidate_k,
                %s::int4 AS bm25_candidate_k,
                %s::int4 AS final_k
        ),
        query_vector AS (
            SELECT quantize_to_rabitq8(%s::vector) AS qv
        ),
        vector_candidates AS (
            SELECT
                arxiv.id,
                (
                    arxiv.{vector_column}
                    <-> (SELECT qv FROM query_vector)
                )::real
                    AS vector_distance
            FROM {table_name} AS arxiv
            WHERE arxiv.{vector_column} IS NOT NULL
            ORDER BY arxiv.{vector_column} <-> (SELECT qv FROM query_vector)
            LIMIT {vector_limit}
        ),
        bm25_candidates AS (
            SELECT
                arxiv.id,
                h.score AS bm25_score
            FROM params AS p
            CROSS JOIN LATERAL psql_bm25s_field_aware_query(
                '{bm25_index_name}'::regclass,
                p.bm25_query,
                p.field_names,
                p.field_weights,
                p.bm25_candidate_k
            ) AS h
            JOIN {table_name} AS arxiv ON arxiv.ctid = h.ctid
        ){filter_candidates_sql},
        candidate_pool AS (
            SELECT id FROM vector_candidates
            UNION
            SELECT id FROM bm25_candidates
            {filter_candidates_union_sql}
        ),
        filtered_docs AS (
            SELECT arxiv.id, arxiv.publish_date
            FROM candidate_pool AS pool
            JOIN {table_name} AS arxiv ON arxiv.id = pool.id
            {filter_clause}
        ),
        pool_max AS (
            SELECT COALESCE(
                MAX(b.bm25_score),
                0.0::real
            ) AS max_bm25_score
            FROM filtered_docs AS docs
            LEFT JOIN bm25_candidates AS b ON b.id = docs.id
        ),
        scored AS (
            SELECT
                docs.id,
                docs.publish_date,
                v.vector_distance,
                COALESCE(b.bm25_score, 0.0::real)
                    AS bm25_score,
                GREATEST(
                    0.0::double precision,
                    1.0::double precision
                        - (
                            (
                                v.vector_distance::double precision
                                * v.vector_distance::double precision
                            ) / 2.0::double precision
                        )
                ) AS vector_sim,
                CASE
                    WHEN max_scores.max_bm25_score > 0.0::real
                        THEN COALESCE(
                            b.bm25_score,
                            0.0::real
                        ) / max_scores.max_bm25_score
                    ELSE 0.0::real
                END AS bm25_norm
            FROM filtered_docs AS docs
            LEFT JOIN vector_candidates AS v ON v.id = docs.id
            LEFT JOIN bm25_candidates AS b ON b.id = docs.id
            CROSS JOIN pool_max AS max_scores
        )
        SELECT
            scored.id,
            scored.vector_distance,
            scored.bm25_score,
            scored.vector_sim,
            scored.bm25_norm,
            (
                {hybrid_weighted_fusion_sql(
                    hybrid_semantic_score_sql(
                        hybrid_vector_component_sql,
                        hybrid_bm25_component_sql,
                        semantic_score_max=semantic_score_max,
                    ),
                    _build_arxiv_recency_score_sql(
                        'scored.publish_date',
                        window_days=recency_window_days,
                    ),
                    semantic_weight=semantic_weight,
                    recency_weight=recency_weight,
                )}
            ) AS fusion_score
        FROM scored
        ORDER BY fusion_score DESC, scored.id
        LIMIT {limit}"""
        values = (
            query_text,
            bm25_fields,
            bm25_field_weights,
            vector_candidate_k,
            bm25_candidate_k,
            limit,
            vector,
            *filter_candidate_values,
            *filtered_values,
        )
        return sql, values

    if has_bm25:
        sql = f"""WITH params AS (
            SELECT
                %s::text AS bm25_query,
                %s::text[] AS field_names,
                %s::real[] AS field_weights,
                %s::int4 AS bm25_candidate_k,
                %s::int4 AS final_k
        ),
        bm25_candidates AS (
            SELECT
                arxiv.id,
                h.score AS bm25_score
            FROM params AS p
            CROSS JOIN LATERAL psql_bm25s_field_aware_query(
                '{bm25_index_name}'::regclass,
                p.bm25_query,
                p.field_names,
                p.field_weights,
                p.bm25_candidate_k
            ) AS h
            JOIN {table_name} AS arxiv ON arxiv.ctid = h.ctid
        ){filter_candidates_sql},
        candidate_pool AS (
            SELECT id FROM bm25_candidates
            {filter_candidates_union_sql}
        ),
        filtered_docs AS (
            SELECT
                arxiv.id,
                arxiv.publish_date,
                COALESCE(candidates.bm25_score, 0.0::real)
                    AS bm25_score
            FROM candidate_pool AS pool
            JOIN {table_name} AS arxiv ON arxiv.id = pool.id
            LEFT JOIN bm25_candidates AS candidates
                ON candidates.id = pool.id
            {filter_clause}
        ),
        pool_max AS (
            SELECT COALESCE(
                MAX(bm25_score),
                0.0::real
            ) AS max_bm25_score
            FROM filtered_docs
        )
        SELECT
            docs.id,
            NULL::real AS vector_distance,
            docs.bm25_score,
            0.0::double precision AS vector_sim,
            CASE
                WHEN max_scores.max_bm25_score > 0.0::real
                    THEN docs.bm25_score
                        / max_scores.max_bm25_score
                ELSE 0.0::real
            END AS bm25_norm,
            (
                {hybrid_weighted_fusion_sql(
                    hybrid_semantic_score_sql(
                        '0.0::double precision',
                        'CASE\n'
                        '                    WHEN max_scores.max_bm25_score > 0.0::real\n'
                        '                        THEN docs.bm25_score\n'
                        '                            / max_scores.max_bm25_score\n'
                        '                    ELSE 0.0::real\n'
                        '                END',
                        semantic_score_max=semantic_score_max,
                    ),
                    _build_arxiv_recency_score_sql(
                        'docs.publish_date',
                        window_days=recency_window_days,
                    ),
                    semantic_weight=semantic_weight,
                    recency_weight=recency_weight,
                )}
            ) AS fusion_score
        FROM filtered_docs AS docs
        CROSS JOIN pool_max AS max_scores
        ORDER BY fusion_score DESC, docs.id
        LIMIT {limit}"""
        values = (
            query_text,
            bm25_fields,
            bm25_field_weights,
            bm25_candidate_k,
            limit,
            *filter_candidate_values,
            *filtered_values,
        )
        return sql, values

    if has_vector:
        sql = f"""WITH params AS (
            SELECT
                %s::int4 AS vector_candidate_k,
                %s::int4 AS final_k
        ),
        query_vector AS (
            SELECT quantize_to_rabitq8(%s::vector) AS qv
        ),
        vector_candidates AS (
            SELECT
                arxiv.id,
                (
                    arxiv.{vector_column}
                    <-> (SELECT qv FROM query_vector)
                )::real
                    AS vector_distance
            FROM {table_name} AS arxiv
            WHERE arxiv.{vector_column} IS NOT NULL
            ORDER BY arxiv.{vector_column} <-> (SELECT qv FROM query_vector)
            LIMIT {vector_limit}
        ){filter_candidates_sql},
        candidate_pool AS (
            SELECT id FROM vector_candidates
            {filter_candidates_union_sql}
        ),
        filtered_docs AS (
            SELECT
                arxiv.id,
                arxiv.publish_date,
                candidates.vector_distance
            FROM candidate_pool AS pool
            JOIN {table_name} AS arxiv ON arxiv.id = pool.id
            LEFT JOIN vector_candidates AS candidates
                ON candidates.id = pool.id
            {filter_clause}
        )
        SELECT
            docs.id,
            docs.vector_distance,
            0.0::real AS bm25_score,
            {vector_only_sim_sql} AS vector_sim,
            0.0::real AS bm25_norm,
            (
                {hybrid_weighted_fusion_sql(
                    hybrid_semantic_score_sql(
                        vector_only_component_sql,
                        '0.0::double precision',
                        semantic_score_max=semantic_score_max,
                    ),
                    _build_arxiv_recency_score_sql(
                        'docs.publish_date',
                        window_days=recency_window_days,
                    ),
                    semantic_weight=semantic_weight,
                    recency_weight=recency_weight,
                )}
            ) AS fusion_score
        FROM filtered_docs AS docs
        ORDER BY fusion_score DESC, docs.id
        LIMIT {limit}"""
        values = (
            vector_candidate_k,
            limit,
            vector,
            *filter_candidate_values,
            *filtered_values,
        )
        return sql, values

    sql = f"""SELECT
        arxiv.id,
        NULL::real AS vector_distance,
        0.0::real AS bm25_score,
        0.0::double precision AS vector_sim,
        0.0::real AS bm25_norm,
        0.0::double precision AS fusion_score
        FROM {table_name} AS arxiv
        {filter_clause}
        ORDER BY arxiv.publish_date DESC NULLS LAST,
            arxiv.citation_count DESC NULLS LAST,
            arxiv.id DESC
        LIMIT %s"""
    values = (*filter_values, limit)
    return sql, values


def build_fetch_arxiv_paper_info_sql(
    *,
    table_name: str,
    ids: list[Any],
    id_type: str,
) -> tuple[str, tuple[Any, ...]]:
    if id_type not in ('id', 'doi'):
        raise ValueError(f'Unsupported arXiv identifier type: {id_type}')
    if id_type == 'doi':
        where_clause = 'arxiv.doi = ANY(%s::text[])'
        values = ([str(value) for value in ids],)
    else:
        where_clause = 'arxiv.id = ANY(%s::citext[])'
        values = ([str(value) for value in ids],)
    sql = f"""SELECT arxiv.id, arxiv.submitter,
        arxiv.authors, arxiv.title, arxiv.comments,
        arxiv.journal_ref, arxiv.doi, arxiv.report_no,
        arxiv.version, arxiv.license,
        arxiv.abstract, arxiv.categories, arxiv.citation_count,
        COALESCE(arxiv.publish_date, 0) AS publish_date,
        COALESCE(arxiv.introduction, '') as introduction,
        arxiv.orgs_ror, arxiv.orgs_nk
        FROM {table_name} AS arxiv
        WHERE {where_clause}
        """
    return sql, values


def build_enriched_arxiv_search_sql(
    *,
    hybrid_sql: str,
    hybrid_values: Sequence[Any],
    table_name: str,
    organization_table_name: str,
) -> tuple[str, tuple[Any, ...]]:
    sql = f"""WITH hybrid AS (
        {hybrid_sql}
    ),
    hybrid_ranked AS (
        SELECT hybrid.*, ROW_NUMBER() OVER () AS search_ordinal
        FROM hybrid
    ),
    enriched_base AS (
        SELECT
            arxiv.id,
            arxiv.submitter,
            arxiv.authors,
            arxiv.title,
            arxiv.comments,
            arxiv.journal_ref,
            arxiv.doi,
            arxiv.report_no,
            arxiv.version,
            arxiv.license,
            arxiv.abstract,
            arxiv.categories,
            arxiv.citation_count,
            COALESCE(arxiv.publish_date, 0) AS publish_date,
            COALESCE(arxiv.introduction, '') AS introduction,
            arxiv.orgs_ror,
            arxiv.orgs_nk,
            hybrid.vector_distance,
            hybrid.bm25_score,
            hybrid.vector_sim,
            hybrid.bm25_norm,
            hybrid.fusion_score,
            hybrid.search_ordinal
        FROM hybrid_ranked AS hybrid
        JOIN {table_name} AS arxiv ON arxiv.id = hybrid.id
    ),
    org_refs AS (
        SELECT matched.id, matched.name, MIN(matched.position) AS first_position
        FROM (
            SELECT
                base.id,
                org.name,
                refs.ordinality::integer AS position
            FROM enriched_base AS base
            CROSS JOIN LATERAL unnest(
                COALESCE(base.orgs_ror, ARRAY[]::text[])
            ) WITH ORDINALITY AS refs(ror_id, ordinality)
            JOIN {organization_table_name} AS org
                ON org.ror_id = refs.ror_id
            WHERE COALESCE(org.name, '') <> ''

            UNION ALL

            SELECT
                base.id,
                org.name,
                (1000000 + refs.ordinality)::integer AS position
            FROM enriched_base AS base
            CROSS JOIN LATERAL unnest(
                COALESCE(base.orgs_nk, ARRAY[]::text[])
            ) WITH ORDINALITY AS refs(nk_id, ordinality)
            JOIN {organization_table_name} AS org
                ON org.nk_id = refs.nk_id
            WHERE COALESCE(org.name, '') <> ''
        ) AS matched
        GROUP BY matched.id, matched.name
    ),
    orgs AS (
        SELECT
            org_refs.id,
            array_agg(
                org_refs.name
                ORDER BY org_refs.first_position
            ) AS organizations
        FROM org_refs
        GROUP BY org_refs.id
    )
    SELECT
        base.id,
        base.submitter,
        base.authors,
        base.title,
        base.comments,
        base.journal_ref,
        base.doi,
        base.report_no,
        base.version,
        base.license,
        base.abstract,
        base.categories,
        base.citation_count,
        base.publish_date,
        base.introduction,
        base.orgs_ror,
        base.orgs_nk,
        COALESCE(orgs.organizations, ARRAY[]::text[]) AS organizations,
        base.vector_distance,
        base.bm25_score,
        base.vector_sim,
        base.bm25_norm,
        base.fusion_score
    FROM enriched_base AS base
    LEFT JOIN orgs ON orgs.id = base.id
    ORDER BY base.search_ordinal"""
    return sql, tuple(hybrid_values)


def build_pubmed_filter_sql(
    *,
    categories: list[str],
    journals: list[str],
    date_range_start: int,
    date_range_end: int,
    date_range_start_precision: Optional[str],
    date_range_end_precision: Optional[str],
    publish_date_start_sql: Callable[[str], str],
    publish_date_end_sql: Callable[[str], str],
    publish_date_day_sql: Callable[[str], str],
    article_alias: str = 'base',
) -> tuple[str, list[Any]]:
    filters: list[str] = []
    values: list[Any] = []
    start_date = range_value_to_date(date_range_start)
    end_date = range_value_to_date(date_range_end)
    if start_date or end_date:
        if start_date and end_date and start_date > end_date:
            raise ValueError(
                'date_range_start must be less than or equal to date_range_end'
            )
        if (
            start_date
            and end_date
            and date_range_start_precision == 'day'
            and date_range_end_precision == 'day'
        ):
            filters.append(f'{article_alias}.publish_date BETWEEN %s AND %s')
            values.extend([date_range_start, date_range_end])
        else:
            publish_date_expr = f'{article_alias}.publish_date'
            filters.append(
                f'{publish_date_end_sql(publish_date_expr)} >= %s '
                f'AND {publish_date_start_sql(publish_date_expr)} <= %s'
            )
            values.extend([start_date or date.min, end_date or date.max])
            requires_day_precision = any(
                precision == 'day'
                for precision in (
                    date_range_start_precision,
                    date_range_end_precision,
                )
            )
            if requires_day_precision:
                filters.append(
                    f'{publish_date_day_sql(publish_date_expr)} <> 0'
                )
    if categories:
        filters.append(f'cardinality({article_alias}.categories) > 0')
        filters.append(
            'commons.text_array_to_search_text('
            f'{article_alias}.categories) ILIKE ANY(%s::text[])'
        )
        values.append([f'%{category}%' for category in categories])
    if journals:
        filters.append(
            '(' + ' OR '.join(
                f"COALESCE({article_alias}.journal_title::text, '') ILIKE %s"
                for _ in journals
            ) + ')'
        )
        values.extend([f'%{name}%' for name in journals])
    return ' AND '.join(filters) if filters else 'TRUE', values


def _build_pubmed_recency_date_sql(
    publish_date_expr: str,
    *,
    publish_date_year_sql: str,
    publish_date_month_sql: Callable[[str], str],
    publish_date_day_sql: Callable[[str], str],
) -> str:
    year = publish_date_year_sql(publish_date_expr)
    month = publish_date_month_sql(publish_date_expr)
    day = publish_date_day_sql(publish_date_expr)
    return f"""CASE
        WHEN {publish_date_expr} IS NULL OR {publish_date_expr} <= 0
            THEN NULL::date
        WHEN {month} = 0
            THEN make_date({year}, 7, 1)
        WHEN {day} = 0
            THEN make_date({year}, {month}, 15)
        ELSE make_date({year}, {month}, {day})
    END"""


def _build_pubmed_recency_score_sql(
    publish_date_expr: str,
    *,
    publish_date_year_sql: str,
    publish_date_month_sql: Callable[[str], str],
    publish_date_day_sql: Callable[[str], str],
    window_days: int,
) -> str:
    return hybrid_linear_recency_score_sql(
        _build_pubmed_recency_date_sql(
            publish_date_expr,
            publish_date_year_sql=publish_date_year_sql,
            publish_date_month_sql=publish_date_month_sql,
            publish_date_day_sql=publish_date_day_sql,
        ),
        window_days=window_days,
    )


def build_fetch_pubmed_article_info_sql(
    *,
    table_name: str,
    ids: list[Any],
    id_type: Literal['id', 'pmid', 'pmcid', 'doi'],
    normalized_ids: list[Any],
    publish_date_year_sql: str,
    publish_date_month_sql: Callable[[str], str],
    publish_date_day_sql: Callable[[str], str],
    publish_date_start_sql: Callable[[str], str],
    publish_date_end_sql: Callable[[str], str],
) -> tuple[str, tuple[Any, ...]]:
    if not ids:
        raise ValueError('ids must not be empty')
    column_map = {
        'id': ('a.pmcid', 'bigint'),
        'pmid': ('a.pmid', 'bigint'),
        'pmcid': ('a.pmcid', 'bigint'),
        'doi': ('a.doi', 'text'),
    }
    column_name, data_type = column_map[id_type]
    publish_date = 'a.publish_date'
    sql = f"""WITH input_ids AS (
        SELECT UNNEST(%s::{data_type}[]) AS match_value
    )
    SELECT a.pmcid AS id,
        a.pmid,
        a.pmcid,
        a.doi,
        a.article_uuid::text AS hash,
        a.title,
        COALESCE(a.abstract, '') AS abstract,
        COALESCE(a.introduction, '') AS introduction,
        COALESCE(a.categories, ARRAY[]::text[]) AS categories,
        a.publish_date,
        {publish_date_year_sql(publish_date)} AS pub_date_year,
        (a.publish_date / 100)::integer AS pub_date_year_month,
        a.publish_date AS pub_date_yyyymmdd,
        {publish_date_start_sql(publish_date)} AS pub_date_first_day,
        {publish_date_end_sql(publish_date)} AS pub_date_last_day,
        NULL::text AS pub_date_source,
        {publish_date_month_sql(publish_date)} AS pub_date_month,
        {publish_date_day_sql(publish_date)} AS pub_date_day,
        COALESCE(a.reference_count, 0) AS reference_count,
        COALESCE(a.citation_count, 0) AS citation_count,
        COALESCE(a.citation_score, 0) AS citation_score,
        COALESCE(a.impact_score, 0) AS impact_score,
        COALESCE(a.impact_meta, '{{}}'::jsonb) AS impact_meta,
        COALESCE(a.journal_title::text, '') AS journal,
        COALESCE(a.authors, ARRAY[]::text[]) AS authors
        FROM {table_name} AS a
        JOIN input_ids AS ids ON {column_name} = ids.match_value"""
    return sql, (normalized_ids,)


def build_enriched_pubmed_search_sql(
    *,
    hybrid_sql: str,
    hybrid_values: Sequence[Any],
    table_name: str,
    publish_date_year_sql: str,
    publish_date_month_sql: Callable[[str], str],
    publish_date_day_sql: Callable[[str], str],
    publish_date_start_sql: Callable[[str], str],
    publish_date_end_sql: Callable[[str], str],
) -> tuple[str, tuple[Any, ...]]:
    publish_date = 'a.publish_date'
    sql = f"""WITH hybrid AS (
        {hybrid_sql}
    ),
    hybrid_ranked AS (
        SELECT hybrid.*, ROW_NUMBER() OVER () AS search_ordinal
        FROM hybrid
    )
    SELECT
        a.pmcid AS id,
        a.pmid,
        a.pmcid,
        a.doi,
        a.article_uuid::text AS hash,
        a.title,
        COALESCE(a.abstract, '') AS abstract,
        COALESCE(a.introduction, '') AS introduction,
        COALESCE(a.categories, ARRAY[]::text[]) AS categories,
        a.publish_date,
        {publish_date_year_sql(publish_date)} AS pub_date_year,
        (a.publish_date / 100)::integer AS pub_date_year_month,
        a.publish_date AS pub_date_yyyymmdd,
        {publish_date_start_sql(publish_date)} AS pub_date_first_day,
        {publish_date_end_sql(publish_date)} AS pub_date_last_day,
        NULL::text AS pub_date_source,
        {publish_date_month_sql(publish_date)} AS pub_date_month,
        {publish_date_day_sql(publish_date)} AS pub_date_day,
        COALESCE(a.reference_count, 0) AS reference_count,
        COALESCE(a.citation_count, 0) AS citation_count,
        COALESCE(a.citation_score, 0) AS citation_score,
        COALESCE(a.impact_score, 0) AS impact_score,
        COALESCE(a.impact_meta, '{{}}'::jsonb) AS impact_meta,
        COALESCE(a.journal_title::text, '') AS journal,
        COALESCE(a.authors, ARRAY[]::text[]) AS authors,
        hybrid.vector_distance,
        hybrid.bm25_score,
        hybrid.vector_sim,
        hybrid.bm25_norm,
        hybrid.fusion_score
    FROM hybrid_ranked AS hybrid
    JOIN {table_name} AS a ON a.pmcid = hybrid.id
    ORDER BY hybrid.search_ordinal"""
    return sql, tuple(hybrid_values)


def build_hybrid_search_pubmed_sql(
    *,
    table_name: str,
    vector_column: str,
    bm25_index_name: str,
    bm25_fields: list[str],
    bm25_field_weights: list[float],
    vector_candidate_k: int,
    bm25_candidate_k: int,
    hybrid_vector_component_sql: str,
    hybrid_bm25_component_sql: str,
    vector_only_sim_sql: str,
    vector_only_component_sql: str,
    semantic_score_max: float,
    semantic_weight: float,
    recency_weight: float,
    recency_window_days: int,
    publish_date_year_sql: Callable[[str], str],
    publish_date_month_sql: Callable[[str], str],
    publish_date_day_sql: Callable[[str], str],
    publish_date_start_sql: Callable[[str], str],
    publish_date_end_sql: Callable[[str], str],
    vector: Optional[str],
    keywords: Sequence[str],
    categories: list[str],
    journals: list[str],
    date_range_start: int,
    date_range_end: int,
    date_range_start_precision: Optional[str],
    date_range_end_precision: Optional[str],
    final_k: int,
) -> tuple[str, tuple[Any, ...]]:
    filter_sql, filter_values = build_pubmed_filter_sql(
        categories=categories,
        journals=journals,
        date_range_start=date_range_start,
        date_range_end=date_range_end,
        date_range_start_precision=date_range_start_precision,
        date_range_end_precision=date_range_end_precision,
        publish_date_start_sql=publish_date_start_sql,
        publish_date_end_sql=publish_date_end_sql,
        publish_date_day_sql=publish_date_day_sql,
        article_alias='art',
    )
    query_text = _build_hybrid_query_text(keywords)
    has_vector = bool(vector)
    has_bm25 = bool(query_text)
    limit = max(int(final_k or 0), 1)
    vector_limit = max(int(vector_candidate_k or 0), limit)
    filter_candidate_limit = max(
        vector_limit,
        int(bm25_candidate_k or 0),
        limit,
    )
    has_filter = bool(filter_values)
    filter_candidates_sql = ''
    filter_candidates_union_sql = ''
    if has_filter:
        filter_candidates_sql = f""",
        filter_candidates AS MATERIALIZED (
            SELECT art.pmcid AS id
            FROM {table_name} AS art
            WHERE {filter_sql}
            ORDER BY art.publish_date DESC NULLS LAST,
                art.citation_count DESC NULLS LAST,
                art.reference_count DESC NULLS LAST,
                art.pmcid DESC
            LIMIT {filter_candidate_limit}
        )"""
        filter_candidates_union_sql = """
            UNION
            SELECT id FROM filter_candidates"""
    filter_candidate_values = tuple(filter_values) if has_filter else ()
    filtered_values = tuple(filter_values)

    if has_vector and has_bm25:
        sql = f"""WITH params AS (
            SELECT
                %s::text AS bm25_query,
                %s::text[] AS field_names,
                %s::real[] AS field_weights,
                %s::int4 AS vector_candidate_k,
                %s::int4 AS bm25_candidate_k,
                %s::int4 AS final_k
        ),
        query_vector AS (
            SELECT quantize_to_rabitq8(%s::vector) AS qv
        ),
        vector_candidates AS (
            SELECT
                art.pmcid AS id,
                (
                    art.{vector_column}
                    <-> (SELECT qv FROM query_vector)
                )::real
                    AS vector_distance
            FROM {table_name} AS art
            WHERE art.{vector_column} IS NOT NULL
            ORDER BY art.{vector_column} <-> (SELECT qv FROM query_vector)
            LIMIT {vector_limit}
        ),
        bm25_candidates AS (
            SELECT
                art.pmcid AS id,
                h.score AS bm25_score
            FROM params AS p
            CROSS JOIN LATERAL psql_bm25s_field_aware_query(
                '{bm25_index_name}'::regclass,
                p.bm25_query,
                p.field_names,
                p.field_weights,
                p.bm25_candidate_k
            ) AS h
            JOIN {table_name} AS art ON art.ctid = h.ctid
        ){filter_candidates_sql},
        candidate_pool AS MATERIALIZED (
            SELECT id FROM vector_candidates
            UNION
            SELECT id FROM bm25_candidates
            {filter_candidates_union_sql}
        ),
        filtered_docs AS MATERIALIZED (
            SELECT
                art.pmcid AS id,
                art.publish_date
            FROM candidate_pool AS pool
            JOIN LATERAL (
                SELECT art.pmcid, art.publish_date
                FROM {table_name} AS art
                WHERE art.pmcid = pool.id
                  AND {filter_sql}
                OFFSET 0
            ) AS art ON TRUE
        ),
        pool_max AS MATERIALIZED (
            SELECT COALESCE(
                MAX(b.bm25_score),
                0.0::real
            ) AS max_bm25_score
            FROM filtered_docs AS docs
            LEFT JOIN bm25_candidates AS b ON b.id = docs.id
        ),
        scored AS (
            SELECT
                docs.id,
                docs.publish_date,
                v.vector_distance,
                COALESCE(b.bm25_score, 0.0::real)
                    AS bm25_score,
                GREATEST(
                    0.0::double precision,
                    1.0::double precision
                        - (
                            (
                                v.vector_distance::double precision
                                * v.vector_distance::double precision
                            ) / 2.0::double precision
                        )
                ) AS vector_sim,
                CASE
                    WHEN max_scores.max_bm25_score > 0.0::real
                        THEN COALESCE(
                            b.bm25_score,
                            0.0::real
                        ) / max_scores.max_bm25_score
                    ELSE 0.0::real
                END AS bm25_norm
            FROM filtered_docs AS docs
            LEFT JOIN vector_candidates AS v ON v.id = docs.id
            LEFT JOIN bm25_candidates AS b ON b.id = docs.id
            CROSS JOIN pool_max AS max_scores
        )
        SELECT
            scored.id,
            scored.vector_distance,
            scored.bm25_score,
            scored.vector_sim,
            scored.bm25_norm,
            (
                {hybrid_weighted_fusion_sql(
                    hybrid_semantic_score_sql(
                        hybrid_vector_component_sql,
                        hybrid_bm25_component_sql,
                        semantic_score_max=semantic_score_max,
                    ),
                    _build_pubmed_recency_score_sql(
                        'scored.publish_date',
                        publish_date_year_sql=publish_date_year_sql,
                        publish_date_month_sql=publish_date_month_sql,
                        publish_date_day_sql=publish_date_day_sql,
                        window_days=recency_window_days,
                    ),
                    semantic_weight=semantic_weight,
                    recency_weight=recency_weight,
                )}
            ) AS fusion_score
        FROM scored
        ORDER BY fusion_score DESC, scored.id
        LIMIT {limit}"""
        values = (
            query_text,
            bm25_fields,
            bm25_field_weights,
            vector_candidate_k,
            bm25_candidate_k,
            limit,
            vector,
            *filter_candidate_values,
            *filtered_values,
        )
        return sql, values

    if has_bm25:
        sql = f"""WITH params AS (
            SELECT
                %s::text AS bm25_query,
                %s::text[] AS field_names,
                %s::real[] AS field_weights,
                %s::int4 AS bm25_candidate_k,
                %s::int4 AS final_k
        ),
        bm25_candidates AS (
            SELECT
                art.pmcid AS id,
                h.score AS bm25_score
            FROM params AS p
            CROSS JOIN LATERAL psql_bm25s_field_aware_query(
                '{bm25_index_name}'::regclass,
                p.bm25_query,
                p.field_names,
                p.field_weights,
                p.bm25_candidate_k
            ) AS h
            JOIN {table_name} AS art ON art.ctid = h.ctid
        ){filter_candidates_sql},
        candidate_pool AS MATERIALIZED (
            SELECT id FROM bm25_candidates
            {filter_candidates_union_sql}
        ),
        filtered_docs AS MATERIALIZED (
            SELECT
                art.pmcid AS id,
                art.publish_date,
                COALESCE(candidates.bm25_score, 0.0::real)
                    AS bm25_score
            FROM candidate_pool AS pool
            LEFT JOIN bm25_candidates AS candidates
                ON candidates.id = pool.id
            JOIN LATERAL (
                SELECT art.pmcid, art.publish_date
                FROM {table_name} AS art
                WHERE art.pmcid = pool.id
                  AND {filter_sql}
                OFFSET 0
            ) AS art ON TRUE
        ),
        pool_max AS MATERIALIZED (
            SELECT COALESCE(
                MAX(bm25_score),
                0.0::real
            ) AS max_bm25_score
            FROM filtered_docs
        )
        SELECT
            docs.id,
            NULL::real AS vector_distance,
            docs.bm25_score,
            0.0::double precision AS vector_sim,
            CASE
                WHEN max_scores.max_bm25_score > 0.0::real
                    THEN docs.bm25_score
                        / max_scores.max_bm25_score
                ELSE 0.0::real
            END AS bm25_norm,
            (
                {hybrid_weighted_fusion_sql(
                    hybrid_semantic_score_sql(
                        '0.0::double precision',
                        '0.6::double precision * CASE\n'
                        '                WHEN max_scores.max_bm25_score > 0.0::real\n'
                        '                    THEN docs.bm25_score\n'
                        '                        / max_scores.max_bm25_score\n'
                        '                ELSE 0.0::real\n'
                        '            END',
                        semantic_score_max=semantic_score_max,
                    ),
                    _build_pubmed_recency_score_sql(
                        'docs.publish_date',
                        publish_date_year_sql=publish_date_year_sql,
                        publish_date_month_sql=publish_date_month_sql,
                        publish_date_day_sql=publish_date_day_sql,
                        window_days=recency_window_days,
                    ),
                    semantic_weight=semantic_weight,
                    recency_weight=recency_weight,
                )}
            ) AS fusion_score
        FROM filtered_docs AS docs
        CROSS JOIN pool_max AS max_scores
        ORDER BY fusion_score DESC, docs.id
        LIMIT {limit}"""
        values = (
            query_text,
            bm25_fields,
            bm25_field_weights,
            bm25_candidate_k,
            limit,
            *filter_candidate_values,
            *filtered_values,
        )
        return sql, values

    if has_vector:
        sql = f"""WITH params AS (
            SELECT
                %s::int4 AS vector_candidate_k,
                %s::int4 AS final_k
        ),
        query_vector AS (
            SELECT quantize_to_rabitq8(%s::vector) AS qv
        ),
        vector_candidates AS (
            SELECT
                art.pmcid AS id,
                (
                    art.{vector_column}
                    <-> (SELECT qv FROM query_vector)
                )::real
                    AS vector_distance
            FROM {table_name} AS art
            WHERE art.{vector_column} IS NOT NULL
            ORDER BY art.{vector_column} <-> (SELECT qv FROM query_vector)
            LIMIT {vector_limit}
        ){filter_candidates_sql},
        candidate_pool AS MATERIALIZED (
            SELECT id FROM vector_candidates
            {filter_candidates_union_sql}
        ),
        filtered_docs AS MATERIALIZED (
            SELECT
                art.pmcid AS id,
                art.publish_date,
                candidates.vector_distance
            FROM candidate_pool AS pool
            LEFT JOIN vector_candidates AS candidates
                ON candidates.id = pool.id
            JOIN LATERAL (
                SELECT art.pmcid, art.publish_date
                FROM {table_name} AS art
                WHERE art.pmcid = pool.id
                  AND {filter_sql}
                OFFSET 0
            ) AS art ON TRUE
        )
        SELECT
            docs.id,
            docs.vector_distance,
            0.0::real AS bm25_score,
            {vector_only_sim_sql} AS vector_sim,
            0.0::real AS bm25_norm,
            (
                {hybrid_weighted_fusion_sql(
                    hybrid_semantic_score_sql(
                        vector_only_component_sql,
                        '0.0::double precision',
                        semantic_score_max=semantic_score_max,
                    ),
                    _build_pubmed_recency_score_sql(
                        'docs.publish_date',
                        publish_date_year_sql=publish_date_year_sql,
                        publish_date_month_sql=publish_date_month_sql,
                        publish_date_day_sql=publish_date_day_sql,
                        window_days=recency_window_days,
                    ),
                    semantic_weight=semantic_weight,
                    recency_weight=recency_weight,
                )}
            ) AS fusion_score
        FROM filtered_docs AS docs
        ORDER BY fusion_score DESC, docs.id
        LIMIT {limit}"""
        values = (
            vector_candidate_k,
            limit,
            vector,
            *filter_candidate_values,
            *filtered_values,
        )
        return sql, values

    sql = f"""SELECT
        art.pmcid AS id,
        NULL::real AS vector_distance,
        0.0::real AS bm25_score,
        0.0::double precision AS vector_sim,
        0.0::real AS bm25_norm,
        0.0::double precision AS fusion_score
        FROM {table_name} AS art
        WHERE {filter_sql}
        ORDER BY art.publish_date DESC NULLS LAST, art.pmcid DESC
        LIMIT %s"""
    values = (*filter_values, limit)
    return sql, values


def build_policy_publish_date_as_date_sql(alias: str = 'd') -> str:
    column = f'{alias}.publish_date'
    year = f'(({column}) / 10000)::integer'
    month = f'((({column}) / 100) %% 100)::integer'
    day = f'(({column}) %% 100)::integer'
    return (
        f'CASE WHEN {column} IS NULL THEN NULL '
        f'ELSE make_date({year}, {month}, {day}) END'
    )


def build_policy_document_prior_penalty_sql(
    *,
    alias: str = 'docs',
    analysis_prior_penalty: float,
    pdf_title_prior_penalty: float,
    print_pdf_title_prior_penalty: float,
    docx_title_prior_penalty: float,
    language_shell_prior_penalty: float,
    lao_print_version_prior_penalty: float,
    lao_paren_pdf_prior_penalty: float,
    auditor_full_report_prior_penalty: float,
    regulation_shell_prior_penalty: float,
    oag_comma_pdf_prior_penalty: float,
) -> str:
    return f"""CASE
        WHEN {alias}.source_slug = 'ca_leginfo_pubinfo'
            AND {alias}.doc_title LIKE 'Analysis for %%'
            THEN {analysis_prior_penalty:.2f}::double precision
        WHEN {alias}.doc_title = 'PDF'
            THEN {pdf_title_prior_penalty:.2f}::double precision
        WHEN {alias}.doc_title = 'Print (PDF)'
            THEN {print_pdf_title_prior_penalty:.2f}::double precision
        WHEN {alias}.doc_title = 'DOCX'
            THEN {docx_title_prior_penalty:.2f}::double precision
        WHEN {alias}.doc_title IN (
            'English',
            'Spanish',
            'Chinese',
            '中文',
            'Español',
            '한국어',
            'Tagalog',
            'Tiếng Việt',
            'Audio VIG',
            '收聽錄音版'
        )
            THEN {language_shell_prior_penalty:.2f}::double precision
        WHEN {alias}.source_slug = 'ca_lao'
            AND {alias}.doc_title = 'Read the Print Version'
            THEN {lao_print_version_prior_penalty:.2f}::double precision
        WHEN {alias}.source_slug = 'ca_lao'
            AND {alias}.doc_title LIKE '%%(PDF)'
            THEN {lao_paren_pdf_prior_penalty:.2f}::double precision
        WHEN {alias}.source_slug = 'ca_state_auditor_reports'
            AND {alias}.doc_title = 'Full Report (PDF)'
            THEN {auditor_full_report_prior_penalty:.2f}::double precision
        WHEN {alias}.source_slug = 'ca_cppa_ccpa_bundle'
            AND {alias}.doc_title LIKE 'Regulations [/%%'
            THEN {regulation_shell_prior_penalty:.2f}::double precision
        WHEN {alias}.source_slug = 'ca_oag_public_resources'
            AND {alias}.doc_title ~ ', pdf$'
            THEN {oag_comma_pdf_prior_penalty:.2f}::double precision
        ELSE 0.0::double precision
    END"""


def build_hybrid_search_policy_sql(
    *,
    doc_table: str,
    chunk_table: str,
    chunk_doc_id_column: str,
    jurisdiction_table: str,
    issuing_body_table: str,
    source_table: str,
    doc_bm25_index: str,
    bm25_fields: list[str],
    bm25_field_weights: list[float],
    vector_chunk_candidate_k: int,
    bm25_candidate_k: int,
    hybrid_vector_component_sql: str,
    hybrid_bm25_component_sql: str,
    vector_only_sim_sql: str,
    vector_only_component_sql: str,
    published_at_sql: str,
    document_prior_penalty_sql: str,
    vector: Optional[str],
    keywords: Sequence[str],
    final_k: int,
) -> tuple[str, tuple[Any, ...]]:
    query_text = _build_hybrid_query_text(keywords)
    has_vector = bool(vector)
    has_bm25 = bool(query_text)
    limit = max(int(final_k or 0), 1)
    vector_chunk_limit = max(int(vector_chunk_candidate_k or 0), limit)

    if has_vector and has_bm25:
        sql = f"""WITH params AS (
            SELECT
                %s::text AS bm25_query,
                %s::text[] AS field_names,
                %s::real[] AS field_weights,
                %s::int4 AS vector_chunk_candidate_k,
                %s::int4 AS bm25_candidate_k,
                %s::int4 AS final_k
        ),
        query_vector AS (
            SELECT quantize_to_rabitq8(%s::vector) AS qv
        ),
        vector_chunk_candidates AS (
            SELECT
                c.id AS chunk_id,
                c.{chunk_doc_id_column} AS doc_id,
                c.source_slug,
                c.content,
                COALESCE(c.content_chars, length(c.content)) AS content_chars,
                c.ordinal,
                (c.vector <-> (SELECT qv FROM query_vector))::real
                    AS vector_distance
            FROM {chunk_table} AS c
            ORDER BY c.vector <-> (SELECT qv FROM query_vector) ASC
            LIMIT {vector_chunk_limit}
        ),
        vector_chunk_ranked AS (
            SELECT
                v.*,
                ROW_NUMBER() OVER (
                    PARTITION BY v.doc_id
                    ORDER BY v.vector_distance ASC, v.chunk_id
                ) AS rn
            FROM vector_chunk_candidates AS v
        ),
        vector_doc_scores AS (
            SELECT
                doc_id,
                MIN(vector_distance) AS vector_distance,
                COUNT(*)::int AS matched_chunks
            FROM vector_chunk_candidates
            GROUP BY doc_id
        ),
        vector_doc_best_chunk AS (
            SELECT
                doc_id,
                chunk_id,
                source_slug,
                content,
                content_chars
            FROM vector_chunk_ranked
            WHERE rn = 1
        ),
        vector_doc_candidates AS (
            SELECT
                s.doc_id,
                s.vector_distance,
                s.matched_chunks,
                b.chunk_id AS top_chunk_id,
                b.source_slug AS source_slug,
                b.content AS top_chunk_content,
                b.content_chars AS top_chunk_chars
            FROM vector_doc_scores AS s
            JOIN vector_doc_best_chunk AS b
              ON b.doc_id = s.doc_id
        ),
        bm25_candidates AS (
            SELECT
                d.id AS doc_id,
                h.score AS bm25_score
            FROM params AS p
            CROSS JOIN LATERAL psql_bm25s_field_aware_query(
                '{doc_bm25_index}'::regclass,
                p.bm25_query,
                p.field_names,
                p.field_weights,
                p.bm25_candidate_k
            ) AS h
            JOIN {doc_table} AS d ON d.ctid = h.ctid
            LEFT JOIN {jurisdiction_table} AS j
                ON j.id = d.jurisdiction_id
            LEFT JOIN {issuing_body_table} AS ib
                ON ib.id = d.issuing_body_id
            LEFT JOIN {source_table} AS src
                ON src.id = d.origin_source_id
        ),
        candidate_pool AS (
            SELECT doc_id FROM vector_doc_candidates
            UNION
            SELECT doc_id FROM bm25_candidates
        ),
        filtered_docs AS (
            SELECT
                d.id AS doc_id,
                d.title AS doc_title,
                d.description,
                d.instrument::text AS instrument,
                d.binding::text AS bindingness,
                d.binding_scope::text AS binding_scope,
                d.canonical_citation,
                d.canonical_key,
                j.code AS jurisdiction_code,
                j.name AS jurisdiction_name,
                ib.id AS issuing_body_id,
                ib.name AS issuing_body,
                d.status::text AS doc_status,
                d.kind::text AS version_kind,
                d.authored_at,
                d.publish_date,
                {published_at_sql} AS published_at,
                d.effective_from,
                d.effective_to,
                d.as_of_date,
                src.slug AS source_slug,
                src.homepage_url AS source_homepage
            FROM candidate_pool AS pool
            JOIN {doc_table} AS d ON d.id = pool.doc_id
            LEFT JOIN {jurisdiction_table} AS j
                ON j.id = d.jurisdiction_id
            LEFT JOIN {issuing_body_table} AS ib
                ON ib.id = d.issuing_body_id
            LEFT JOIN {source_table} AS src
                ON src.id = d.origin_source_id
        ),
        pool_max AS (
            SELECT COALESCE(
                MAX(b.bm25_score),
                0.0::real
            ) AS max_bm25_score
            FROM filtered_docs AS docs
            LEFT JOIN bm25_candidates AS b ON b.doc_id = docs.doc_id
        ),
        scored AS (
            SELECT
                docs.*,
                v.top_chunk_id,
                v.top_chunk_content,
                v.top_chunk_chars,
                v.matched_chunks,
                v.vector_distance,
                COALESCE(b.bm25_score, 0.0::real)
                    AS bm25_score,
                GREATEST(
                    0.0::double precision,
                    1.0::double precision
                        - (
                            (
                                v.vector_distance::double precision
                                * v.vector_distance::double precision
                            ) / 2.0::double precision
                        )
                ) AS vector_sim,
                CASE
                    WHEN max_scores.max_bm25_score > 0.0::real
                        THEN COALESCE(
                            b.bm25_score,
                            0.0::real
                        ) / max_scores.max_bm25_score
                    ELSE 0.0::real
                END AS bm25_norm,
                {document_prior_penalty_sql}
                    AS document_prior_penalty
            FROM filtered_docs AS docs
            LEFT JOIN vector_doc_candidates AS v
                ON v.doc_id = docs.doc_id
            LEFT JOIN bm25_candidates AS b
                ON b.doc_id = docs.doc_id
            CROSS JOIN pool_max AS max_scores
        )
        SELECT
            scored.doc_id::text AS doc_id,
            scored.doc_title,
            scored.description,
            scored.source_slug,
            scored.instrument,
            scored.bindingness,
            scored.binding_scope,
            scored.canonical_citation,
            scored.canonical_key,
            scored.jurisdiction_code,
            scored.jurisdiction_name,
            scored.issuing_body_id::text AS issuing_body_id,
            scored.issuing_body,
            scored.doc_status,
            scored.version_kind,
            scored.authored_at,
            scored.publish_date,
            scored.published_at,
            scored.effective_from,
            scored.effective_to,
            scored.as_of_date,
            scored.source_homepage,
            scored.top_chunk_id::text AS top_chunk_id,
            scored.top_chunk_content,
            scored.top_chunk_chars,
            scored.matched_chunks,
            scored.vector_distance,
            scored.bm25_score,
            scored.vector_sim,
            scored.bm25_norm,
            scored.document_prior_penalty,
            (
                {hybrid_vector_component_sql}
                + {hybrid_bm25_component_sql}
                - scored.document_prior_penalty
            ) AS fusion_score
        FROM scored
        ORDER BY fusion_score DESC, scored.doc_id
        LIMIT {limit}"""
        values = (
            query_text,
            bm25_fields,
            bm25_field_weights,
            vector_chunk_candidate_k,
            bm25_candidate_k,
            limit,
            vector,
        )
        return sql, values

    if has_bm25:
        sql = f"""WITH params AS (
            SELECT
                %s::text AS bm25_query,
                %s::text[] AS field_names,
                %s::real[] AS field_weights,
                %s::int4 AS bm25_candidate_k,
                %s::int4 AS final_k
        ),
        bm25_candidates AS (
            SELECT
                d.id AS doc_id,
                h.score AS bm25_score
            FROM params AS p
            CROSS JOIN LATERAL psql_bm25s_field_aware_query(
                '{doc_bm25_index}'::regclass,
                p.bm25_query,
                p.field_names,
                p.field_weights,
                p.bm25_candidate_k
            ) AS h
            JOIN {doc_table} AS d ON d.ctid = h.ctid
            LEFT JOIN {jurisdiction_table} AS j
                ON j.id = d.jurisdiction_id
            LEFT JOIN {issuing_body_table} AS ib
                ON ib.id = d.issuing_body_id
            LEFT JOIN {source_table} AS src
                ON src.id = d.origin_source_id
        ),
        filtered_docs AS (
            SELECT
                d.id AS doc_id,
                d.title AS doc_title,
                d.description,
                src.slug AS source_slug,
                d.instrument::text AS instrument,
                d.binding::text AS bindingness,
                d.binding_scope::text AS binding_scope,
                d.canonical_citation,
                d.canonical_key,
                j.code AS jurisdiction_code,
                j.name AS jurisdiction_name,
                ib.id AS issuing_body_id,
                ib.name AS issuing_body,
                d.status::text AS doc_status,
                d.kind::text AS version_kind,
                d.authored_at,
                d.publish_date,
                {published_at_sql} AS published_at,
                d.effective_from,
                d.effective_to,
                d.as_of_date,
                src.homepage_url AS source_homepage,
                candidates.bm25_score
            FROM bm25_candidates AS candidates
            JOIN {doc_table} AS d ON d.id = candidates.doc_id
            LEFT JOIN {jurisdiction_table} AS j
                ON j.id = d.jurisdiction_id
            LEFT JOIN {issuing_body_table} AS ib
                ON ib.id = d.issuing_body_id
            LEFT JOIN {source_table} AS src
                ON src.id = d.origin_source_id
        ),
        pool_max AS (
            SELECT COALESCE(
                MAX(bm25_score),
                0.0::real
            ) AS max_bm25_score
            FROM filtered_docs
        ),
        scored AS (
            SELECT
                docs.*,
                CASE
                    WHEN max_scores.max_bm25_score > 0.0::real
                        THEN docs.bm25_score
                            / max_scores.max_bm25_score
                    ELSE 0.0::real
                END AS bm25_norm
            FROM filtered_docs AS docs
            CROSS JOIN pool_max AS max_scores
        )
        SELECT
            scored.doc_id::text AS doc_id,
            scored.doc_title,
            scored.description,
            scored.source_slug,
            scored.instrument,
            scored.bindingness,
            scored.binding_scope,
            scored.canonical_citation,
            scored.canonical_key,
            scored.jurisdiction_code,
            scored.jurisdiction_name,
            scored.issuing_body_id::text AS issuing_body_id,
            scored.issuing_body,
            scored.doc_status,
            scored.version_kind,
            scored.authored_at,
            scored.publish_date,
            scored.published_at,
            scored.effective_from,
            scored.effective_to,
            scored.as_of_date,
            scored.source_homepage,
            NULL::text AS top_chunk_id,
            NULL::text AS top_chunk_content,
            NULL::integer AS top_chunk_chars,
            NULL::int4 AS matched_chunks,
            NULL::real AS vector_distance,
            scored.bm25_score,
            0.0::double precision AS vector_sim,
            scored.bm25_norm,
            {hybrid_bm25_component_sql} AS fusion_score
        FROM scored
        ORDER BY fusion_score DESC, scored.doc_id
        LIMIT {limit}"""
        values = (
            query_text,
            bm25_fields,
            bm25_field_weights,
            bm25_candidate_k,
            limit,
        )
        return sql, values

    if has_vector:
        sql = f"""WITH params AS (
            SELECT
                %s::int4 AS vector_chunk_candidate_k,
                %s::int4 AS final_k
        ),
        query_vector AS (
            SELECT quantize_to_rabitq8(%s::vector) AS qv
        ),
        vector_chunk_candidates AS (
            SELECT
                c.id AS chunk_id,
                c.{chunk_doc_id_column} AS doc_id,
                c.source_slug,
                c.content,
                COALESCE(c.content_chars, length(c.content)) AS content_chars,
                c.ordinal,
                (c.vector <-> (SELECT qv FROM query_vector))::real
                    AS vector_distance
            FROM {chunk_table} AS c
            ORDER BY c.vector <-> (SELECT qv FROM query_vector) ASC
            LIMIT {vector_chunk_limit}
        ),
        vector_chunk_ranked AS (
            SELECT
                v.*,
                ROW_NUMBER() OVER (
                    PARTITION BY v.doc_id
                    ORDER BY v.vector_distance ASC, v.chunk_id
                ) AS rn
            FROM vector_chunk_candidates AS v
        ),
        vector_doc_scores AS (
            SELECT
                doc_id,
                MIN(vector_distance) AS vector_distance,
                COUNT(*)::int AS matched_chunks
            FROM vector_chunk_candidates
            GROUP BY doc_id
        ),
        vector_doc_best_chunk AS (
            SELECT
                doc_id,
                chunk_id,
                source_slug,
                content,
                content_chars
            FROM vector_chunk_ranked
            WHERE rn = 1
        ),
        filtered_docs AS (
            SELECT
                d.id AS doc_id,
                d.title AS doc_title,
                d.description,
                b.source_slug,
                d.instrument::text AS instrument,
                d.binding::text AS bindingness,
                d.binding_scope::text AS binding_scope,
                d.canonical_citation,
                d.canonical_key,
                j.code AS jurisdiction_code,
                j.name AS jurisdiction_name,
                ib.id AS issuing_body_id,
                ib.name AS issuing_body,
                d.status::text AS doc_status,
                d.kind::text AS version_kind,
                d.authored_at,
                d.publish_date,
                {published_at_sql} AS published_at,
                d.effective_from,
                d.effective_to,
                d.as_of_date,
                src.homepage_url AS source_homepage,
                b.chunk_id AS top_chunk_id,
                b.content AS top_chunk_content,
                b.content_chars AS top_chunk_chars,
                s.matched_chunks,
                s.vector_distance
            FROM vector_doc_scores AS s
            JOIN vector_doc_best_chunk AS b ON b.doc_id = s.doc_id
            JOIN {doc_table} AS d ON d.id = s.doc_id
            LEFT JOIN {jurisdiction_table} AS j
                ON j.id = d.jurisdiction_id
            LEFT JOIN {issuing_body_table} AS ib
                ON ib.id = d.issuing_body_id
            LEFT JOIN {source_table} AS src
                ON src.id = d.origin_source_id
        )
        SELECT
            docs.doc_id::text AS doc_id,
            docs.doc_title,
            docs.description,
            docs.source_slug,
            docs.instrument,
            docs.bindingness,
            docs.binding_scope,
            docs.canonical_citation,
            docs.canonical_key,
            docs.jurisdiction_code,
            docs.jurisdiction_name,
            docs.issuing_body_id::text AS issuing_body_id,
            docs.issuing_body,
            docs.doc_status,
            docs.version_kind,
            docs.authored_at,
            docs.publish_date,
            docs.published_at,
            docs.effective_from,
            docs.effective_to,
            docs.as_of_date,
            docs.source_homepage,
            docs.top_chunk_id::text AS top_chunk_id,
            docs.top_chunk_content,
            docs.top_chunk_chars,
            docs.matched_chunks,
            docs.vector_distance,
            0.0::real AS bm25_score,
            {vector_only_sim_sql} AS vector_sim,
            0.0::real AS bm25_norm,
            {vector_only_component_sql} AS fusion_score
        FROM filtered_docs AS docs
        ORDER BY fusion_score DESC, docs.doc_id
        LIMIT {limit}"""
        values = (
            vector_chunk_candidate_k,
            limit,
            vector,
        )
        return sql, values

    sql = f"""SELECT
        d.id::text AS doc_id,
        d.title AS doc_title,
        d.description,
        src.slug AS source_slug,
        d.instrument::text AS instrument,
        d.binding::text AS bindingness,
        d.binding_scope::text AS binding_scope,
        d.canonical_citation,
        d.canonical_key,
        j.code AS jurisdiction_code,
        j.name AS jurisdiction_name,
        ib.id::text AS issuing_body_id,
        ib.name AS issuing_body,
        d.status::text AS doc_status,
        d.kind::text AS version_kind,
        d.authored_at,
        d.publish_date,
        {published_at_sql} AS published_at,
        d.effective_from,
        d.effective_to,
        d.as_of_date,
        src.homepage_url AS source_homepage,
        NULL::text AS top_chunk_id,
        NULL::text AS top_chunk_content,
        NULL::integer AS top_chunk_chars,
        NULL::int4 AS matched_chunks,
        NULL::real AS vector_distance,
        0.0::real AS bm25_score,
        0.0::double precision AS vector_sim,
        0.0::real AS bm25_norm,
        0.0::double precision AS fusion_score
    FROM {doc_table} AS d
    LEFT JOIN {jurisdiction_table} AS j
        ON j.id = d.jurisdiction_id
    LEFT JOIN {issuing_body_table} AS ib
        ON ib.id = d.issuing_body_id
    LEFT JOIN {source_table} AS src
        ON src.id = d.origin_source_id
    WHERE TRUE
    ORDER BY coalesce(
        d.as_of_date,
        d.effective_from,
        {published_at_sql},
        d.authored_at
    ) DESC NULLS LAST, d.id DESC
    LIMIT %s"""
    return sql, (limit,)


CHUNK_HYBRID_VECTOR_CANDIDATE_K = 20
CHUNK_HYBRID_BM25_CANDIDATE_K = 20


def template_hybrid_chunks_in_document(
    *,
    table_name: str,
    bm25_index_name: str,
    document_filter_sql: str,
    candidate_id_column: str,
    order_column: str,
    query_vector: Optional[str],
    query_text: Optional[str],
    document_id_value: Any,
    limit: int,
    vector_candidate_k: int = CHUNK_HYBRID_VECTOR_CANDIDATE_K,
    bm25_candidate_k: int = CHUNK_HYBRID_BM25_CANDIDATE_K,
    vector_conf_full_distance: float,
    vector_conf_zero_distance: float,
    bm25_weight: float,
) -> tuple[str, tuple[Any, ...]]:
    has_vector = bool(query_vector)
    has_bm25 = bool(query_text)
    final_k = max(int(limit or 0), 1)
    vector_k = max(int(vector_candidate_k or 0), final_k)
    bm25_k = max(int(bm25_candidate_k or 0), final_k)
    values: list[Any] = []

    params_cte = [
        '%s::int4 AS final_k',
    ]
    values.append(final_k)

    if has_vector:
        params_cte.append('%s::int4 AS vector_candidate_k')
        values.append(vector_k)
    if has_bm25:
        params_cte.extend([
            '%s::text AS bm25_query',
            '%s::int4 AS bm25_candidate_k',
        ])
        values.extend([query_text, bm25_k])

    ctes = [
        'params AS (',
        '    SELECT',
        '        ' + ',\n        '.join(params_cte),
        ')',
    ]

    if has_vector:
        ctes.extend([
            ', query_vector AS (',
            '    SELECT quantize_to_rabitq8(%s::vector) AS qv',
            ')',
            ', vector_candidates AS (',
            '    SELECT',
            f'        c.{candidate_id_column} AS candidate_id,',
            f'        c.{order_column} AS order_key,',
            '        (c.vector <-> (SELECT qv FROM query_vector))::real',
            '            AS vector_distance',
            f'    FROM {table_name} AS c',
            f'    WHERE {document_filter_sql.format(alias="c")}',
            '    ORDER BY',
            '        c.vector <-> (SELECT qv FROM query_vector) ASC,',
            f'        c.{order_column} ASC',
            f'    LIMIT {vector_k}',
            ')',
        ])
        values.extend([
            query_vector,
            document_id_value,
        ])

    if has_bm25:
        ctes.extend([
            ', bm25_candidates AS (',
            '    SELECT',
            f'        c.{candidate_id_column} AS candidate_id,',
            f'        c.{order_column} AS order_key,',
            '        psql_bm25s_score_query(',
            '            c.content,',
            f"            '{bm25_index_name}'::regclass,",
            '            (SELECT bm25_query FROM params),',
            '            TRUE,',
            '            NULL,',
            '            FALSE,',
            '            TRUE',
            '        ) AS bm25_score',
            f'    FROM {table_name} AS c',
            f'    WHERE {document_filter_sql.format(alias="c")}',
            '      AND psql_bm25s_match_query(',
            '        c.content,',
            f"        '{bm25_index_name}'::regclass,",
            '        (SELECT bm25_query FROM params),',
            '        TRUE,',
            '        NULL,',
            '        FALSE,',
            '        TRUE',
            '    )',
            '    ORDER BY bm25_score DESC,',
            f'        c.{order_column} ASC',
            f'    LIMIT {bm25_k}',
            ')',
        ])
        values.append(document_id_value)

    if has_vector and has_bm25:
        ctes.extend([
            ', candidate_pool AS (',
            '    SELECT candidate_id FROM vector_candidates',
            '    UNION',
            '    SELECT candidate_id FROM bm25_candidates',
            ')',
        ])
    elif has_vector:
        ctes.extend([
            ', candidate_pool AS (',
            '    SELECT candidate_id FROM vector_candidates',
            ')',
        ])
    elif has_bm25:
        ctes.extend([
            ', candidate_pool AS (',
            '    SELECT candidate_id FROM bm25_candidates',
            ')',
        ])
    else:
        return '', tuple()

    if has_bm25:
        ctes.extend([
            ', pool_max AS (',
            '    SELECT COALESCE(MAX(bm25_score), 0.0::real)',
            '        AS max_bm25_score',
            '    FROM bm25_candidates',
            ')',
        ])

    score_fields = [
        '        c.content,',
        f'        c.{order_column} AS order_key,',
    ]
    if has_vector:
        score_fields.extend([
            '        v.vector_distance,',
            '        GREATEST(',
            '            0.0::double precision,',
            '            1.0::double precision',
            '                - (',
            '                    (',
            '                        v.vector_distance::double precision',
            '                        * v.vector_distance::double precision',
            '                    ) / 2.0::double precision',
            '                )',
            '        ) AS vector_sim,',
        ])
    else:
        score_fields.extend([
            '        NULL::real AS vector_distance,',
            '        0.0::double precision AS vector_sim,',
        ])

    if has_bm25:
        score_fields.extend([
            '        COALESCE(b.bm25_score, 0.0::real) AS bm25_score,',
            '        CASE',
            '            WHEN max_scores.max_bm25_score > 0.0::real',
            '                THEN COALESCE(b.bm25_score, 0.0::real)',
            '                    / max_scores.max_bm25_score',
            '            ELSE 0.0::real',
            '        END AS bm25_norm',
        ])
    else:
        score_fields.extend([
            '        0.0::real AS bm25_score,',
            '        0.0::real AS bm25_norm',
        ])

    ctes.extend([
        ', scored AS (',
        '    SELECT',
        '\n'.join(score_fields),
        '    FROM candidate_pool AS pool',
        f'    JOIN {table_name} AS c',
        f'        ON c.{candidate_id_column} = pool.candidate_id',
    ])

    if has_vector:
        ctes.extend([
            '    LEFT JOIN vector_candidates AS v',
            '        ON v.candidate_id = c.' + candidate_id_column,
        ])
    if has_bm25:
        ctes.extend([
            '    LEFT JOIN bm25_candidates AS b',
            '        ON b.candidate_id = c.' + candidate_id_column,
            '    CROSS JOIN pool_max AS max_scores',
        ])
    ctes.append(')')

    vector_component_sql = hybrid_vector_component_sql(
        full_distance=vector_conf_full_distance,
        zero_distance=vector_conf_zero_distance,
    )
    bm25_component_sql = hybrid_bm25_component_sql(weight=bm25_weight)

    if has_vector and has_bm25:
        hybrid_score_sql = (
            f'({vector_component_sql} + {bm25_component_sql})'
        )
    elif has_vector:
        hybrid_score_sql = vector_component_sql
    else:
        hybrid_score_sql = bm25_component_sql

    sql = f"""WITH {''.join(ctes)}
SELECT
    content,
    vector_distance,
    bm25_score,
    vector_sim,
    bm25_norm,
    {hybrid_score_sql} AS hybrid_score
FROM scored
ORDER BY hybrid_score DESC,
    COALESCE(vector_distance, 1.0e9::real) ASC,
    order_key ASC
LIMIT {final_k}"""

    return sql, tuple(values)


async def query_hybrid_chunks_in_document(
    *,
    table_name: str,
    bm25_index_name: str,
    document_filter_sql: str,
    candidate_id_column: str,
    order_column: str,
    query_vector: Optional[str],
    topic_or_keyword: str,
    document_id_value: Any,
    limit: int,
    vector_candidate_k: int = CHUNK_HYBRID_VECTOR_CANDIDATE_K,
    bm25_candidate_k: int = CHUNK_HYBRID_BM25_CANDIDATE_K,
    vector_conf_full_distance: float,
    vector_conf_zero_distance: float,
    bm25_weight: float,
) -> list[str]:
    query_text = build_phrase_query(topic_or_keyword or '')
    sql, values = template_hybrid_chunks_in_document(
        table_name=table_name,
        bm25_index_name=bm25_index_name,
        document_filter_sql=document_filter_sql,
        candidate_id_column=candidate_id_column,
        order_column=order_column,
        query_vector=query_vector,
        query_text=query_text,
        document_id_value=document_id_value,
        limit=limit,
        vector_candidate_k=vector_candidate_k,
        bm25_candidate_k=bm25_candidate_k,
        vector_conf_full_distance=vector_conf_full_distance,
        vector_conf_zero_distance=vector_conf_zero_distance,
        bm25_weight=bm25_weight,
    )
    if not sql:
        return []
    rows = await execute_query(sql, values, access_mode='read')
    return [row.get('content') or '' for row in rows]


__all__ = [
    'build_add_chat_history_sql',
    'build_api_key_storage_statements',
    'build_arxiv_filter_sql',
    'build_cleanup_sys_cache_sql',
    'build_cleanup_hamster_runs_sql',
    'build_cleanup_sys_chunks_sql',
    'build_create_session_sql',
    'build_delete_stale_document_chunks_sql',
    'build_delay_upstream_start_slot_sql',
    'build_fetch_policy_chunks_sql',
    'build_fetch_arxiv_paper_info_sql',
    'build_fetch_policy_document_sql',
    'build_fetch_pubmed_article_info_sql',
    'build_fetch_usage_sql',
    'build_get_active_api_key_sql',
    'build_get_chat_history_sql',
    'build_get_chunk_readiness_stats_sql',
    'build_get_query_cache',
    'build_get_session_sql',
    'build_get_upstream_next_allowed_at_sql',
    'build_get_usage_plan_sql',
    'build_enriched_arxiv_search_sql',
    'build_enriched_pubmed_search_sql',
    'build_hybrid_search_arxiv_sql',
    'build_hybrid_search_policy_sql',
    'build_hybrid_search_pubmed_sql',
    'build_hamster_run_storage_statements',
    'build_increment_usage_sql',
    'build_github_repo_storage_statements',
    'build_insert_api_key_sql',
    'build_insert_hamster_run_sql',
    'build_insert_arxiv_metadata_sql',
    'build_list_api_keys_sql',
    'build_load_oai_task_sql',
    'build_mark_oai_completed_sql',
    'build_markdown_priority_queue_storage_statements',
    'build_claim_github_document_preprocess_sql',
    'build_claim_markdown_backfill_item_sql',
    'build_claim_markdown_priority_queue_item_sql',
    'build_claim_preprocess_item_sql',
    'build_note_upstream_error_sql',
    'build_oai_progress_storage_statements',
    'build_policy_knowledge_cutoff_sql',
    'build_policy_document_prior_penalty_sql',
    'build_policy_publish_date_as_date_sql',
    'build_pubmed_filter_sql',
    'build_record_oai_attempt_sql',
    'build_delete_markdown_priority_queue_item_sql',
    'build_release_worker_claim_sql',
    'build_resolve_policy_doc_id_sql',
    'build_revoke_api_key_sql',
    'build_upsert_arxiv_metadata_sql',
    'build_upsert_pubmed_article_sql',
    'build_upsert_pubmed_citations_sql',
    'build_update_pubmed_impact_metrics_sql',
    'build_save_oai_resumption_token_sql',
    'build_session_schema_statements',
    'build_sys_chunks_storage_statements',
    'build_touch_api_key_last_used_sql',
    'build_try_acquire_upstream_start_slot_sql',
    'build_update_document_intro_sql',
    'build_update_document_vector_sql',
    'build_update_session_sql',
    'build_update_session_tokens_sql',
    'build_upsert_markdown_priority_queue_sql',
    'build_upsert_pubmed_journal_sql',
    'build_reset_oai_progress_sql',
    'build_upsert_document_chunk_sql',
    'build_upstream_gate_storage_statements',
    'build_usage_storage_statements',
    'build_try_claim_worker_task_sql',
    'build_worker_claim_storage_statements',
    'CHUNK_HYBRID_BM25_CANDIDATE_K',
    'CHUNK_HYBRID_VECTOR_CANDIDATE_K',
    'hybrid_bm25_component_sql',
    'hybrid_linear_recency_score_sql',
    'hybrid_semantic_score_sql',
    'hybrid_vector_component_sql',
    'hybrid_weighted_fusion_sql',
    'query_hybrid_chunks_in_document',
    'template_hybrid_chunks_in_document',
    'template_upsert_query_cache',
]
