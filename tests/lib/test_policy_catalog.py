import pytest

from api.lifecycle import required_ii42_contracts
from api.sitemaps import DATASETS
from lib import llm, policy
from lib.policy_catalog import POLICY_CATALOG, PolicyJurisdiction
from lib.sql import build_policy_knowledge_cutoff_sql


pytestmark = pytest.mark.unit


@pytest.mark.parametrize('item', POLICY_CATALOG)
def test_catalog_drives_every_policy_route(item):
    code = item.public_code
    assert PolicyJurisdiction(item.key).value == code
    assert policy.normalize_policy_jurisdiction(item.key) == code
    assert policy.normalize_policy_jurisdiction(code.lower()) == code
    config = policy.POLICY_CORPORA_BY_KEY[item.key]
    assert config.doc_ii42_index in required_ii42_contracts()
    assert config.chunk_ii42_index in required_ii42_contracts()
    assert f'policy_{item.key}' in DATASETS


def test_agent_keeps_language_and_distinct_legal_regime_without_moving_fields():
    item = {
        'id': 'Policy:KZ:37de234f-afc5-41af-8c41-23d99f5bc5bb',
        'title': 'AIFC rules',
        'extended': {
            'corpus_code': 'KZ',
            'jurisdiction_code': 'KZ-AIFC',
            'language': 'ru',
            'bindingness': 'unknown',
            'effective_to': '2020-01-01',
            'ii42_score': 10,
        },
    }
    compact = llm._compact_search_result_entry(item, 'query_policy_tool')
    assert compact['id'] == item['id']
    assert compact['extended'] == {
        key: value for key, value in item['extended'].items() if key != 'ii42_score'
    }
    assert 'language' not in compact


def test_missing_publication_is_not_replaced_with_effective_or_snapshot_date():
    assert (
        policy._select_publish_date(
            {
                'published_at': None,
                'as_of_date': '2026-09-08',
                'effective_from': '2028-01-01',
                'authored_at': '2026-01-01',
            }
        )
        is None
    )


def test_cutoff_uses_indexable_publication_max_not_legal_event_dates():
    sql = build_policy_knowledge_cutoff_sql(doc_table='commons.data_policy_sg')
    assert 'SELECT MAX(publish_date)' in sql
    assert 'as_of_date' not in sql
    assert 'effective_from' not in sql
    assert 'authored_at' not in sql


def test_source_url_prefers_document_and_rejects_non_web_targets():
    assert (
        policy._build_url_source(
            {
                'document_url': 'https://example.org/act/1',
                'source_homepage': 'https://example.org',
            }
        )
        == 'https://example.org/act/1'
    )
    assert (
        policy._build_url_source(
            {
                'document_url': 'javascript:alert(1)',
                'source_homepage': 'https://example.org',
            }
        )
        == 'https://example.org'
    )
    assert policy._build_url_source({'document_url': 'zip://archive/file'}) == ''
