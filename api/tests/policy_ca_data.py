import asyncio
import os
import re
from pathlib import Path

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=PROJECT_ROOT / '.env')
os.environ.setdefault(
    'POLICY_CA_SCHEMA',
    'sage_us_ca_candidate_20260401_normalized',
)

from lib.retrieval.db import execute_query_async
from lib.retrieval.policy_ca_config import policy_ca_table
from lib.retrieval.shared import DEFAULT_EMBEDDING_MODEL


async def _get_policy_ca_sample_async() -> dict:
    sql = f"""
        WITH candidate_chunks AS (
            SELECT c.doc_text_id,
                   c.id AS chunk_id,
                   c.source_slug,
                   c.content
            FROM {policy_ca_table('chunk')} AS c
            JOIN {policy_ca_table('embedding')} AS e ON e.chunk_id = c.id
            WHERE e.model = %s
              AND e.embedding_256 IS NOT NULL
              AND c.content IS NOT NULL
              AND length(c.content) > 120
              AND c.source_slug IS NOT NULL
            ORDER BY c.id DESC
            LIMIT 200
        )
        SELECT c.doc_text_id::text AS doc_text_id,
               c.chunk_id::text AS chunk_id,
               c.source_slug,
               c.content,
               dw.title AS doc_title,
               dw.instrument::text AS instrument,
               dv.status::text AS doc_status,
               dw.binding::text AS bindingness,
               dw.binding_scope::text AS binding_scope,
               j.code AS jurisdiction_code,
               ib.name AS issuing_body
        FROM candidate_chunks AS c
        JOIN {policy_ca_table('doc_text')} AS dt ON dt.id = c.doc_text_id
        JOIN {policy_ca_table('doc_version')} AS dv ON dv.id = dt.doc_version_id
        JOIN {policy_ca_table('doc_work')} AS dw ON dw.id = dv.doc_work_id
        LEFT JOIN {policy_ca_table('jurisdiction')} AS j
            ON j.id = dw.jurisdiction_id
        LEFT JOIN {policy_ca_table('issuing_body')} AS ib
            ON ib.id = dw.issuing_body_id
        WHERE dw.instrument IS NOT NULL
          AND dv.status IS NOT NULL
          AND dw.binding IS NOT NULL
          AND dw.binding_scope IS NOT NULL
          AND j.code IS NOT NULL
          AND ib.name IS NOT NULL
        ORDER BY c.chunk_id DESC
        LIMIT 1
    """
    rows = await execute_query_async(
        sql,
        (DEFAULT_EMBEDDING_MODEL,),
        access_mode='read',
    )
    if not rows:
        raise AssertionError('No policy_ca sample row with embedding found.')
    row = rows[0]
    doc_text_id = (row.get('doc_text_id') or '').strip()
    chunk_id = (row.get('chunk_id') or '').strip()
    source_slug = (row.get('source_slug') or '').strip()
    if not doc_text_id or not chunk_id or not source_slug:
        raise AssertionError(
            'policy_ca sample row is missing required fields.')
    return {
        'doc_text_id': doc_text_id,
        'chunk_id': chunk_id,
        'source_slug': source_slug,
        'content': (row.get('content') or '').strip(),
        'doc_title': (row.get('doc_title') or '').strip(),
        'instrument': (row.get('instrument') or '').strip(),
        'doc_status': (row.get('doc_status') or '').strip(),
        'bindingness': (row.get('bindingness') or '').strip(),
        'binding_scope': (row.get('binding_scope') or '').strip(),
        'jurisdiction_code': (row.get('jurisdiction_code') or '').strip(),
        'issuing_body': (row.get('issuing_body') or '').strip(),
    }


def get_policy_ca_sample() -> dict:
    return asyncio.run(_get_policy_ca_sample_async())


def build_topic_from_content(content: str) -> str:
    words = re.findall(r'[A-Za-z]{6,}', content or '')
    if words:
        return ' '.join(words[:8])
    text = (content or '').strip()
    return text[:120] if text else 'stormwater management requirements'
