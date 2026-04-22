import pytest

import lib.arxiv as arxiv
import lib.policy_ca as policy_ca
import lib.pubmed as pubmed


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_query_arxiv_tool_disables_refine_and_enables_rerank(monkeypatch):
    captured: dict = {}

    async def fake_query_arxiv(
        topic,
        max_results=0,
        config=None,
        agent_request=False,
        debug=False,
    ):
        del debug
        captured['topic'] = topic
        captured['max_results'] = max_results
        captured['config'] = config
        captured['agent_request'] = agent_request
        return []

    monkeypatch.setattr(arxiv, 'query_arxiv', fake_query_arxiv)

    await arxiv.query_arxiv_tool(
        'cuda kernels',
        5,
        categories=['cs', 'cs.LG'],
    )

    assert captured['topic'] == 'cuda kernels'
    assert captured['max_results'] == 5
    assert captured['agent_request'] is True
    assert captured['config'].refine_query is False
    assert captured['config'].rerank is True
    assert captured['config'].categories == ['cs.LG']


@pytest.mark.anyio
async def test_query_pubmed_tool_disables_refine_and_enables_rerank(
    monkeypatch,
):
    captured: dict = {}

    async def fake_query_pubmed(
        topic,
        max_results=0,
        config=None,
        agent_request=False,
        debug=False,
    ):
        del debug
        captured['topic'] = topic
        captured['max_results'] = max_results
        captured['config'] = config
        captured['agent_request'] = agent_request
        return []

    monkeypatch.setattr(pubmed, 'query_pubmed', fake_query_pubmed)

    await pubmed.query_pubmed_tool(
        'glp-1 agonists',
        3,
        journal=['The Lancet'],
    )

    assert captured['topic'] == 'glp-1 agonists'
    assert captured['max_results'] == 3
    assert captured['agent_request'] is True
    assert captured['config'].refine_query is False
    assert captured['config'].rerank is True
    assert captured['config'].journal == ['The Lancet']


@pytest.mark.anyio
async def test_query_policy_ca_tool_disables_refine_and_enables_rerank(
    monkeypatch,
):
    captured: dict = {}

    async def fake_query_policy_ca(
        topic,
        max_results=0,
        config=None,
        agent_request=False,
        debug=False,
    ):
        del debug
        captured['topic'] = topic
        captured['max_results'] = max_results
        captured['config'] = config
        captured['agent_request'] = agent_request
        return []

    monkeypatch.setattr(policy_ca, 'query_policy_ca', fake_query_policy_ca)

    await policy_ca.query_policy_ca_tool('overtime rules', 4)

    assert captured['topic'] == 'overtime rules'
    assert captured['max_results'] == 4
    assert captured['agent_request'] is True
    assert captured['config'].refine_query is False
    assert captured['config'].rerank is True
