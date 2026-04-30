import asyncio
import re
from pathlib import Path

from dotenv import load_dotenv


REPO_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(dotenv_path=REPO_ROOT / '.env')

from lib.db import execute_query
from lib.policy import policy_table


POLICY_TABLES = {
    'US-CA': ('data_policy_ca', 'data_policy_ca_chunks', 'policy_ca_doc_id'),
    'US-TX': ('data_policy_tx', 'data_policy_tx_chunks', 'policy_tx_doc_id'),
    'US-WA': ('data_policy_wa', 'data_policy_wa_chunks', 'policy_wa_doc_id'),
}


async def _get_policy_sample_async(jurisdiction: str = 'US-CA') -> dict:
    doc_table, chunk_table, doc_id_column = POLICY_TABLES[jurisdiction]
    sql = f"""
        WITH candidate_chunks AS (
            SELECT c.{doc_id_column},
                   c.id AS chunk_id,
                   c.source_slug,
                   c.content
            FROM {policy_table(chunk_table)} AS c
            WHERE c.content IS NOT NULL
              AND length(c.content) > 120
              AND c.source_slug IS NOT NULL
            ORDER BY c.id DESC
            LIMIT 200
        )
        SELECT c.{doc_id_column}::text AS doc_id,
               c.chunk_id::text AS chunk_id,
               c.source_slug,
               c.content,
               d.title AS doc_title,
               d.instrument::text AS instrument,
               d.status::text AS doc_status,
               d.binding::text AS bindingness,
               d.binding_scope::text AS binding_scope,
               j.code AS jurisdiction_code,
               ib.name AS issuing_body
        FROM candidate_chunks AS c
        JOIN {policy_table(doc_table)} AS d ON d.id = c.{doc_id_column}
        LEFT JOIN {policy_table('data_policy_jurisdiction')} AS j
            ON j.id = d.jurisdiction_id
        LEFT JOIN {policy_table('data_policy_issuing_body')} AS ib
            ON ib.id = d.issuing_body_id
        WHERE d.instrument IS NOT NULL
          AND d.status IS NOT NULL
          AND d.binding IS NOT NULL
          AND d.binding_scope IS NOT NULL
          AND j.code IS NOT NULL
          AND ib.name IS NOT NULL
        ORDER BY c.chunk_id DESC
        LIMIT 1
    """
    rows = await execute_query(sql, access_mode='read')
    if not rows:
        raise AssertionError('No policy sample row with embedding found.')
    row = rows[0]
    doc_id = (row.get('doc_id') or '').strip()
    chunk_id = (row.get('chunk_id') or '').strip()
    source_slug = (row.get('source_slug') or '').strip()
    if not doc_id or not chunk_id or not source_slug:
        raise AssertionError(
            'policy sample row is missing required fields.')
    return {
        'doc_id': doc_id,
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


def get_policy_sample(jurisdiction: str = 'US-CA') -> dict:
    return asyncio.run(_get_policy_sample_async(jurisdiction))


def build_topic_from_content(content: str) -> str:
    words = re.findall(r'[A-Za-z]{6,}', content or '')
    if words:
        return ' '.join(words[:8])
    text = (content or '').strip()
    return text[:120] if text else 'stormwater management requirements'
