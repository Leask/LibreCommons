from typing import Any, Optional

from lib.bm25_backend import build_phrase_query
from lib.db import execute_query
from lib.retrieval import (
    HYBRID_BM25_WEIGHT,
    HYBRID_VECTOR_CONF_FULL_DISTANCE,
    HYBRID_VECTOR_CONF_ZERO_DISTANCE,
    hybrid_bm25_component_sql,
    hybrid_vector_component_sql,
)


CHUNK_HYBRID_VECTOR_CANDIDATE_K = 20
CHUNK_HYBRID_BM25_CANDIDATE_K = 20
CHUNK_HYBRID_VECTOR_CONF_FULL_DISTANCE = HYBRID_VECTOR_CONF_FULL_DISTANCE
CHUNK_HYBRID_VECTOR_CONF_ZERO_DISTANCE = HYBRID_VECTOR_CONF_ZERO_DISTANCE
CHUNK_HYBRID_BM25_WEIGHT = HYBRID_BM25_WEIGHT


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

    vector_component_sql = hybrid_vector_component_sql()
    bm25_component_sql = hybrid_bm25_component_sql()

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
    )
    if not sql:
        return []
    rows = await execute_query(sql, values, access_mode='read')
    return [row.get('content') or '' for row in rows]
