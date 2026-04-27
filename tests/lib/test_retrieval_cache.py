from lib.retrieval import QUERY_CACHE_TABLE, pack_query_key
from lib.sql import template_get_query_cache


def test_pack_query_key_has_no_version_prefix() -> None:
    key = pack_query_key({
        'dataset': 'arxiv',
        'topic': ['Hello', 'World'],
    })

    assert key == (
        '{"dataset": "arxiv", "topic": ["hello", "world"]}'
    )
    assert 'cache_version' not in key


def test_template_get_query_cache_uses_packed_key() -> None:
    sql, values = template_get_query_cache(
        QUERY_CACHE_TABLE,
        pack_query_key({
            'dataset': 'pubmed',
            'topic': 'abc',
        }),
    )

    assert 'FROM commons.sys_cache' in sql
    assert values == ('{"dataset": "pubmed", "topic": "abc"}',)
