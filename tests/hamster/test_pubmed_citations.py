import asyncio

from hamster.pubmed_citations import (
    PUBMED_ARTICLE_TABLE,
    PUBMED_CITATION_TABLE,
    PubMedImpactMaintenanceWorker,
)


def test_pubmed_impact_worker_updates_oldest_article():
    query_calls = []
    claim_calls = []
    release_calls = []

    async def fake_query(sql, params=None, **kwargs):
        query_calls.append((sql, params, kwargs))
        return [{
            'pmcid': 123,
            'previous_reference_count': 2,
            'previous_citation_count': 3,
            'previous_citation_score': 0.4,
            'previous_impact_score': 1.2,
            'computed_reference_count': 10,
            'computed_citation_count': 11,
            'computed_citation_score': 0.8,
            'computed_impact_score': 2.5,
            'stored_reference_count': 10,
            'stored_citation_count': 11,
            'stored_citation_score': 0.8,
            'stored_impact_score': 2.5,
            'reference_count_changed': True,
            'citation_count_changed': True,
            'citation_score_changed': True,
            'impact_score_changed': True,
        }]

    async def fake_claim(**kwargs):
        claim_calls.append(kwargs)
        return True

    async def fake_release(**kwargs):
        release_calls.append(kwargs)

    worker = PubMedImpactMaintenanceWorker(
        query_fn=fake_query,
        claim_fn=fake_claim,
        release_claim_fn=fake_release,
        worker_id='00000000-0000-0000-0000-000000000005',
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'pubmed_impact_maintenance',
        'stats': {
            'checked': 1,
            'updated_articles': 1,
            'reference_count_changed': 1,
            'citation_count_changed': 1,
            'citation_score_changed': 1,
            'impact_score_changed': 1,
            'errors': 0,
        },
        'operations': [{
            'pmcid': 123,
            'computed_reference_count': 10,
            'computed_citation_count': 11,
            'stored_reference_count': 10,
            'stored_citation_count': 11,
            'computed_citation_score': 0.8,
            'computed_impact_score': 2.5,
            'stored_citation_score': 0.8,
            'stored_impact_score': 2.5,
        }],
        'active': True,
    }
    assert len(query_calls) == 1
    sql, params, kwargs = query_calls[0]
    assert params is None
    assert kwargs == {'access_mode': 'primary'}
    assert f'FROM {PUBMED_ARTICLE_TABLE}' in sql
    assert f'FROM {PUBMED_CITATION_TABLE} AS citation' in sql
    assert 'ORDER BY updated_at ASC, pmcid ASC' in sql
    assert 'outgoing_edges AS' in sql
    assert 'SELECT citation.ctid' in sql
    assert 'citation.pmcid IS NOT NULL' in sql
    assert 'citation.pmid IS NOT NULL' in sql
    assert 'citation.doi IS NOT NULL' in sql
    assert 'UNION' in sql
    assert 'COUNT(DISTINCT citation.by_pmcid)' in sql
    assert 'GREATEST(' in sql
    assert 'incoming_sources AS' in sql
    assert 'citation_score = metrics.citation_score::real' in sql
    assert 'impact_score = metrics.impact_score::real' in sql
    assert 'impact_meta = jsonb_build_object(' in sql
    assert 'updated_at = CURRENT_TIMESTAMP' in sql
    assert claim_calls == [{
        'task_key': 'maintenance:pubmed_impact',
        'task_type': 'pubmed_impact_maintenance',
        'worker_id': '00000000-0000-0000-0000-000000000005',
        'lease_seconds': worker.lease_seconds,
    }]
    assert release_calls == [{
        'task_key': 'maintenance:pubmed_impact',
        'worker_id': '00000000-0000-0000-0000-000000000005',
    }]


def test_pubmed_impact_worker_reports_idle_when_no_articles():
    async def fake_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        return []

    async def fake_claim(**kwargs):
        del kwargs
        return True

    async def fake_release(**kwargs):
        del kwargs

    worker = PubMedImpactMaintenanceWorker(
        query_fn=fake_query,
        claim_fn=fake_claim,
        release_claim_fn=fake_release,
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'pubmed_impact_maintenance',
        'stats': {
            'checked': 0,
            'updated_articles': 0,
            'reference_count_changed': 0,
            'citation_count_changed': 0,
            'citation_score_changed': 0,
            'impact_score_changed': 0,
            'errors': 0,
        },
        'operations': [],
        'active': False,
    }


def test_pubmed_impact_worker_reports_errors():
    async def fake_query(sql, params=None, **kwargs):
        del sql, params, kwargs
        raise RuntimeError('boom')

    async def fake_claim(**kwargs):
        del kwargs
        return True

    async def fake_release(**kwargs):
        del kwargs

    worker = PubMedImpactMaintenanceWorker(
        query_fn=fake_query,
        claim_fn=fake_claim,
        release_claim_fn=fake_release,
    )

    result = asyncio.run(worker.run_cycle())

    assert result == {
        'dataset': 'pubmed_impact_maintenance',
        'stats': {
            'checked': 0,
            'updated_articles': 0,
            'reference_count_changed': 0,
            'citation_count_changed': 0,
            'citation_score_changed': 0,
            'impact_score_changed': 0,
            'errors': 1,
        },
        'operations': [],
        'active': True,
    }
