import pytest

import lib.arxiv as arxiv
import lib.policy_ca as policy_ca
import lib.pubmed as pubmed
import lib.tools as tools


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
        ['cuda kernels', 'gpu programming'],
        5,
        categories=['cs', 'cs.LG'],
    )

    assert captured['topic'] == ['cuda kernels', 'gpu programming']
    assert captured['max_results'] == 5
    assert captured['agent_request'] is True
    assert captured['config'].refine_query is False
    assert captured['config'].rerank is True
    assert captured['config'].categories == ['cs.LG']


@pytest.mark.anyio
async def test_query_arxiv_list_topic_skips_refine_and_splits_query_paths(
    monkeypatch,
):
    captured: dict = {}

    async def fake_refine_query(_topic):
        raise AssertionError('list topic should not be refined')

    async def fake_text_encode(value, query=False):
        captured['embedding'] = (value, query)
        return [0.1, 0.2]

    def fake_template_hybrid_search_arxiv(
        table_name,
        vector,
        keywords,
        **kwargs,
    ):
        del table_name, kwargs
        captured['vector'] = vector
        captured['keywords'] = keywords
        return 'SELECT 1 WHERE false', ()

    async def fake_execute_query(*_args, **_kwargs):
        return []

    monkeypatch.setattr(arxiv, 'refine_query', fake_refine_query)
    monkeypatch.setattr(arxiv, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        arxiv,
        'template_hybrid_search_arxiv',
        fake_template_hybrid_search_arxiv,
    )
    monkeypatch.setattr(arxiv, 'execute_query', fake_execute_query)

    config = arxiv.QueryConfigurationArxiv(
        refine_query=True,
        rerank=False,
        refresh=True,
    )
    result = await arxiv.query_arxiv(
        ['cuda kernels', 'gpu memory'],
        max_results=2,
        config=config,
    )

    assert result == []
    assert captured['embedding'] == ('cuda kernels, gpu memory', True)
    assert captured['keywords'] == ['cuda kernels', 'gpu memory']


@pytest.mark.anyio
async def test_query_arxiv_string_topic_refines_to_list(monkeypatch):
    captured: dict = {}

    async def fake_refine_query(topic):
        captured['refine_topic'] = topic
        return ['cuda kernels', 'gpu memory']

    async def fake_text_encode(value, query=False):
        captured['embedding'] = (value, query)
        return [0.1, 0.2]

    def fake_template_hybrid_search_arxiv(
        table_name,
        vector,
        keywords,
        **kwargs,
    ):
        del table_name, vector, kwargs
        captured['keywords'] = keywords
        return 'SELECT 1 WHERE false', ()

    async def fake_execute_query(*_args, **_kwargs):
        return []

    monkeypatch.setattr(arxiv, 'refine_query', fake_refine_query)
    monkeypatch.setattr(arxiv, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        arxiv,
        'template_hybrid_search_arxiv',
        fake_template_hybrid_search_arxiv,
    )
    monkeypatch.setattr(arxiv, 'execute_query', fake_execute_query)

    config = arxiv.QueryConfigurationArxiv(
        refine_query=True,
        rerank=False,
        refresh=True,
    )
    result = await arxiv.query_arxiv(
        'cuda papers',
        max_results=2,
        config=config,
    )

    assert result == []
    assert captured['refine_topic'] == 'cuda papers'
    assert captured['embedding'] == ('cuda kernels, gpu memory', True)
    assert captured['keywords'] == ['cuda kernels', 'gpu memory']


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
        ['glp-1 agonists', 'diabetes treatment'],
        3,
        journal=['The Lancet'],
    )

    assert captured['topic'] == ['glp-1 agonists', 'diabetes treatment']
    assert captured['max_results'] == 3
    assert captured['agent_request'] is True
    assert captured['config'].refine_query is False
    assert captured['config'].rerank is True
    assert captured['config'].journal == ['The Lancet']


@pytest.mark.anyio
async def test_query_pubmed_list_topic_skips_refine_and_splits_query_paths(
    monkeypatch,
):
    captured: dict = {}

    async def fake_refine_query(_topic):
        raise AssertionError('list topic should not be refined')

    async def fake_text_encode(value, query=False):
        captured['embedding'] = (value, query)
        return [0.1, 0.2]

    def fake_template_hybrid_search_pubmed(
        table_name,
        vector,
        keywords,
        **kwargs,
    ):
        del table_name, vector, kwargs
        captured['keywords'] = keywords
        return 'SELECT 1 WHERE false', ()

    async def fake_execute_query(*_args, **_kwargs):
        return []

    monkeypatch.setattr(pubmed, 'refine_query', fake_refine_query)
    monkeypatch.setattr(pubmed, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        pubmed,
        'template_hybrid_search_pubmed',
        fake_template_hybrid_search_pubmed,
    )
    monkeypatch.setattr(pubmed, 'execute_query', fake_execute_query)

    config = pubmed.QueryConfigurationPubMed(
        refine_query=True,
        rerank=False,
        refresh=True,
    )
    result = await pubmed.query_pubmed(
        ['glp-1 agonists', 'diabetes treatment'],
        max_results=2,
        config=config,
    )

    assert result == []
    assert captured['embedding'] == (
        'glp-1 agonists, diabetes treatment',
        True,
    )
    assert captured['keywords'] == ['glp-1 agonists', 'diabetes treatment']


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

    await policy_ca.query_policy_ca_tool(
        ['overtime rules', 'agricultural workers'],
        4,
    )

    assert captured['topic'] == ['overtime rules', 'agricultural workers']
    assert captured['max_results'] == 4
    assert captured['agent_request'] is True
    assert captured['config'].refine_query is False
    assert captured['config'].rerank is True


@pytest.mark.anyio
async def test_query_policy_ca_list_topic_skips_refine_and_splits_query_paths(
    monkeypatch,
):
    captured: dict = {}

    async def fake_refine_query(_topic):
        raise AssertionError('list topic should not be refined')

    async def fake_text_encode(value, query=False):
        captured['embedding'] = (value, query)
        return [0.1, 0.2]

    def fake_template_hybrid_search_policy_ca(
        table_name,
        vector,
        keywords,
        **kwargs,
    ):
        del table_name, vector, kwargs
        captured['keywords'] = keywords
        return 'SELECT 1 WHERE false', ()

    async def fake_execute_query(*_args, **_kwargs):
        return []

    monkeypatch.setattr(policy_ca, 'refine_query', fake_refine_query)
    monkeypatch.setattr(policy_ca, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        policy_ca,
        'template_hybrid_search_policy_ca',
        fake_template_hybrid_search_policy_ca,
    )
    monkeypatch.setattr(policy_ca, 'execute_query', fake_execute_query)

    config = policy_ca.QueryConfigurationPolicyCA(
        refine_query=True,
        rerank=False,
        refresh=True,
    )
    result = await policy_ca.query_policy_ca(
        ['overtime rules', 'agricultural workers'],
        max_results=2,
        config=config,
    )

    assert result == []
    assert captured['embedding'] == (
        'overtime rules, agricultural workers',
        True,
    )
    assert captured['keywords'] == ['overtime rules', 'agricultural workers']


@pytest.mark.anyio
async def test_query_chunks_in_document_uses_hybrid_topic_list(monkeypatch):
    captured: dict = {}

    async def fake_get_chunks_ready(_document_id):
        return True

    async def fake_text_encode(value, query=False):
        captured['embedding'] = (value, query)
        return [[0.1, 0.2]]

    async def fake_query_hybrid_chunks_in_document(**kwargs):
        captured['hybrid_kwargs'] = kwargs
        return ['chunk text']

    monkeypatch.setattr(tools, 'get_chunks_ready', fake_get_chunks_ready)
    monkeypatch.setattr(tools, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        tools,
        'query_hybrid_chunks_in_document',
        fake_query_hybrid_chunks_in_document,
    )

    result = await tools.query_chunks_in_document(
        'arxiv:2501.01234',
        ['cuda kernels', 'gpu memory'],
        limit=3,
    )

    assert result == ['chunk text']
    assert captured['embedding'] == (['cuda kernels, gpu memory'], True)
    assert captured['hybrid_kwargs']['topic_or_keyword'] == (
        'cuda kernels, gpu memory'
    )
