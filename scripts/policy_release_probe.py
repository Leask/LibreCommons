"""Run no-AI business probes against isolated, built policy candidates.

Requires normal Commons POSTGRES_* credentials. Only this process redirects
the policy registry to candidate relations; serving application configuration
is not changed. Query-cache writes are disabled in this diagnostic process.
"""

import argparse
import asyncio
from dataclasses import replace
import json
import time
from unittest.mock import AsyncMock, patch

from dotenv import load_dotenv
from scripts.policy_release_build import CORPORA, RELEASE


async def probe(corpora):
    # These modules capture deployment settings at import time.
    from lib import policy
    from lib.db import clean_db, execute_query, init_db
    from tests.api.policy_data import build_topic_from_content

    await init_db()
    try:
        for key in corpora:
            original = policy.POLICY_CORPORA_BY_KEY[key]
            config = replace(
                original,
                doc_table=f'commons.data_policy_{key}_{RELEASE}',
                chunk_table=f'commons.data_policy_{key}_chunks_{RELEASE}',
                doc_ii42_index=f'commons.data_policy_{key}__doc__{RELEASE}_idx',
                chunk_ii42_index=f'commons.data_policy_{key}__chunk__{RELEASE}_idx',
            )
            policy.POLICY_CORPORA_BY_KEY[key] = config
            policy.POLICY_CORPORA_BY_CODE[config.public_code.lower()] = config
            sample = (
                await execute_query(
                    f'SELECT id::text,title,text_content FROM {config.doc_table} '
                    'WHERE octet_length(text_content) BETWEEN 200 AND 20000 LIMIT 1',
                    access_mode='read',
                )
            )[0]
            identifier = f'Policy:{config.public_code}:{sample["id"]}'
            topic = build_topic_from_content(sample['text_content'])
            start = time.monotonic()
            meta = await policy.get_policy_meta_by_id(identifier)
            assert meta['id'] == identifier, meta
            _, markdown = await policy.get_policy_markdown_content(identifier, True)
            assert sample['text_content'] in markdown
            chunks = await policy.query_policy_chunks_in_document(
                identifier,
                [topic],
                limit=2,
            )
            assert chunks, identifier
            with patch.object(policy, 'upsert_cache_async', new=AsyncMock()):
                results = await policy.query_policy(
                    [topic],
                    max_results=2,
                    config=policy.QueryConfigurationPolicy(
                        jurisdictions=[config.public_code],
                        refresh=True,
                        refine_query=False,
                        rerank=False,
                    ),
                )
            assert results, identifier
            assert all(
                r['id'].startswith(f'Policy:{config.public_code}:') for r in results
            )
            print(
                json.dumps(
                    {
                        'corpus': key,
                        'meta_id': identifier,
                        'query_count': len(results),
                        'chunks': len(chunks),
                        'elapsed': round(time.monotonic() - start, 3),
                    }
                ),
                flush=True,
            )
    finally:
        await clean_db()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('corpora', nargs='+', choices=CORPORA)
    load_dotenv()
    asyncio.run(probe(parser.parse_args().corpora))
