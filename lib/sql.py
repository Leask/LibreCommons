import json
from typing import Any, Optional

from lib.db import build_phrase_query, execute_query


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
            ', vector_candidates AS (',
            '    SELECT',
            f'        c.{candidate_id_column} AS candidate_id,',
            f'        c.{order_column} AS order_key,',
            '        (c.vector <-> %s::vector::halfvec)::real',
            '            AS vector_distance',
            f'    FROM {table_name} AS c',
            f'    WHERE {document_filter_sql.format(alias="c")}',
            '    ORDER BY',
            '        c.vector <-> %s::vector::halfvec ASC,',
            f'        c.{order_column} ASC',
            '    LIMIT (SELECT vector_candidate_k FROM params)',
            ')',
        ])
        values.extend([
            query_vector,
            document_id_value,
            query_vector,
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
            '    LIMIT (SELECT bm25_candidate_k FROM params)',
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
LIMIT (SELECT final_k FROM params)"""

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
    'CHUNK_HYBRID_BM25_CANDIDATE_K',
    'CHUNK_HYBRID_VECTOR_CANDIDATE_K',
    'hybrid_bm25_component_sql',
    'hybrid_linear_recency_score_sql',
    'hybrid_semantic_score_sql',
    'hybrid_vector_component_sql',
    'hybrid_weighted_fusion_sql',
    'query_hybrid_chunks_in_document',
    'template_get_query_cache',
    'template_hybrid_chunks_in_document',
    'template_upsert_query_cache',
]
