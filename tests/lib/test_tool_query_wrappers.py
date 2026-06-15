import pytest

import lib.arxiv as arxiv
import lib.policy as policy
import lib.pubmed as pubmed
import lib.sql as sql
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

    monkeypatch.setattr(tools, 'query_arxiv', fake_query_arxiv)

    await tools.query_arxiv_tool(
        ['cuda kernels', 'gpu programming'],
        5,
        categories=['cs', 'cs.LG'],
    )

    assert captured['topic'] == ['cuda kernels', 'gpu programming']
    assert captured['max_results'] == 5
    assert captured['agent_request'] is True
    assert captured['config'].refine_query is False
    assert captured['config'].rerank is True
    assert captured['config'].categories == ['cs', 'cs.LG']


@pytest.mark.anyio
async def test_query_policy_tool_searches_all_policy_states_by_default(
    monkeypatch,
):
    captured: dict = {}

    async def fake_query_policy(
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

    monkeypatch.setattr(tools, 'query_policy', fake_query_policy)

    await tools.query_policy_tool(['water rights'], 3)

    assert captured['topic'] == ['water rights']
    assert captured['max_results'] == 3
    assert captured['agent_request'] is True
    assert captured['config'].refine_query is False
    assert captured['config'].rerank is True
    assert captured['config'].jurisdictions is None


@pytest.mark.anyio
async def test_query_github_tool_uses_chunk_query_config(monkeypatch):
    captured: dict = {}

    async def fake_query_github_documents(
        topic,
        max_results=0,
        config=None,
    ):
        captured['topic'] = topic
        captured['max_results'] = max_results
        captured['config'] = config
        return []

    monkeypatch.setattr(
        tools,
        'query_github_documents',
        fake_query_github_documents,
    )
    monkeypatch.setattr(
        tools,
        'count_github_documents_needing_chunks',
        lambda **_kwargs: asyncio.sleep(0, result=0),
    )

    await tools.query_github_tool(
        ['runtime setup', 'gpu'],
        4,
        repos=['intelligent-internet/ii-commons-dev'],
        branch='main',
    )

    assert captured['topic'] == 'runtime setup, gpu'
    assert captured['max_results'] == 4
    assert captured['config'].refine_query is False
    assert captured['config'].rerank is True
    assert captured['config'].repos == ['intelligent-internet/ii-commons-dev']
    assert captured['config'].branch == 'main'


@pytest.mark.anyio
async def test_query_arxiv_tool_normalizes_filter_start_date(monkeypatch):
    captured: dict = {}

    async def fake_query_arxiv(
        topic,
        max_results=0,
        config=None,
        agent_request=False,
        debug=False,
    ):
        del topic, max_results, agent_request, debug
        captured['config'] = config
        return []

    monkeypatch.setattr(tools, 'query_arxiv', fake_query_arxiv)

    await tools.query_arxiv_tool(
        ['cuda kernels'],
        5,
        date_range_start=20260401,
        date_range_end=20260428,
    )

    assert captured['config'].date_range_start == 20260400
    assert captured['config'].date_range_end == 20260428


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
async def test_query_arxiv_embedding_failure_falls_back_to_bm25(
    monkeypatch,
):
    captured: dict = {}

    async def fake_text_encode(_value, query=False):
        del query
        raise RuntimeError('tei unavailable')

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

    monkeypatch.setattr(arxiv, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        arxiv,
        'template_hybrid_search_arxiv',
        fake_template_hybrid_search_arxiv,
    )
    monkeypatch.setattr(arxiv, 'execute_query', fake_execute_query)

    result = await arxiv.query_arxiv(
        ['cuda kernels', 'gpu memory'],
        max_results=2,
        config=arxiv.QueryConfigurationArxiv(
            refine_query=False,
            rerank=False,
            refresh=True,
        ),
    )

    assert result == []
    assert captured['vector'] is None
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
async def test_query_arxiv_uses_enriched_search_rows(monkeypatch):
    enqueue_calls = []

    async def fake_text_encode(_value, query=False):
        del query
        return [0.1, 0.2]

    def fake_template_hybrid_search_arxiv(*_args, **_kwargs):
        return 'SELECT enriched arxiv row', ()

    async def fake_execute_query(*_args, **_kwargs):
        return [{
            'id': '2501.00001',
            'submitter': '',
            'authors': ['Ada Lovelace'],
            'title': 'Example arXiv paper',
            'comments': '',
            'journal_ref': '',
            'doi': '',
            'report_no': '',
            'version': 1,
            'license': '',
            'abstract': 'Example abstract.',
            'introduction': '',
            'categories': ['cs.LG'],
            'citation_count': 3,
            'publish_date': 20250101,
            'organizations': ['Example Lab'],
            'vector_distance': 0.2,
            'bm25_score': 1.0,
            'vector_sim': 0.9,
            'bm25_norm': 1.0,
            'fusion_score': 0.8,
        }]

    async def fail_get_meta(*_args, **_kwargs):
        raise AssertionError('query path should not refetch arXiv metadata')

    async def fake_upsert_cache(*_args, **_kwargs):
        return None

    monkeypatch.setattr(arxiv, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        arxiv,
        'template_hybrid_search_arxiv',
        fake_template_hybrid_search_arxiv,
    )
    monkeypatch.setattr(arxiv, 'execute_query', fake_execute_query)
    monkeypatch.setattr(arxiv, 'get_arxiv_paper_info_by_id', fail_get_meta)
    monkeypatch.setattr(arxiv, 'upsert_cache_async', fake_upsert_cache)
    monkeypatch.setattr(
        arxiv,
        'request_markdown_priority_for_documents_soon',
        lambda documents: enqueue_calls.append(documents),
    )

    result = await arxiv.query_arxiv(
        ['example'],
        max_results=1,
        config=arxiv.QueryConfigurationArxiv(refresh=True),
    )

    assert result[0]['id'] == 'arXiv:2501.00001'
    assert result[0]['organizations'] == ['Example Lab']
    assert enqueue_calls == [result]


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

    monkeypatch.setattr(tools, 'query_pubmed', fake_query_pubmed)

    await tools.query_pubmed_tool(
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


def test_pubmed_normalize_categories_drops_corpus_names():
    assert pubmed.normalize_categories([
        'PubMed',
        'PMC',
        'PubMed Central',
        'Review',
        'Research Article',
        'Review',
    ]) == ['Review', 'Research Article']


def test_pubmed_category_filter_uses_fuzzy_matching():
    filter_sql, values = sql.build_pubmed_filter_sql(
        categories=['Review'],
        journals=[],
        date_range_start=0,
        date_range_end=0,
        date_range_start_precision=None,
        date_range_end_precision=None,
        publish_date_start_sql=lambda expr: expr,
        publish_date_end_sql=lambda expr: expr,
        publish_date_day_sql=lambda expr: expr,
        article_alias='art',
    )

    assert 'ILIKE ANY' in filter_sql
    assert values == [['%Review%']]


def test_pubmed_hybrid_search_filters_after_candidate_lookup():
    generated_sql, _values = sql.build_hybrid_search_pubmed_sql(
        table_name='commons.data_pubmed',
        vector_column='vector',
        bm25_index_name='commons.data_pubmed__title_abstract__bm25_idx',
        bm25_fields=['title', 'abstract'],
        bm25_field_weights=[2.0, 1.0],
        vector_candidate_k=300,
        bm25_candidate_k=300,
        hybrid_vector_component_sql='0.0::double precision',
        hybrid_bm25_component_sql='0.0::double precision',
        vector_only_sim_sql='0.0::double precision',
        vector_only_component_sql='0.0::double precision',
        semantic_score_max=1.6,
        semantic_weight=0.95,
        recency_weight=0.05,
        recency_window_days=1825,
        publish_date_year_sql=lambda expr: f'({expr} / 10000)',
        publish_date_month_sql=lambda expr: f'(({expr} / 100) % 100)',
        publish_date_day_sql=lambda expr: f'({expr} % 100)',
        publish_date_start_sql=lambda expr: expr,
        publish_date_end_sql=lambda expr: expr,
        vector='[0,0,0]',
        keywords=['ai cancer diagnosis'],
        categories=['Review'],
        journals=[],
        date_range_start=0,
        date_range_end=0,
        date_range_start_precision=None,
        date_range_end_precision=None,
        final_k=20,
    )
    compact_sql = ' '.join(generated_sql.split())

    assert 'candidate_pool AS MATERIALIZED' in generated_sql
    assert 'filtered_docs AS MATERIALIZED' in generated_sql
    assert 'pool_max AS MATERIALIZED' in generated_sql
    assert 'JOIN LATERAL' in generated_sql
    assert 'art.pmcid = pool.id' in generated_sql
    assert 'OFFSET 0' in generated_sql
    assert (
        'JOIN commons.data_pubmed AS art ON art.pmcid = pool.id'
        not in compact_sql
    )


def test_arxiv_category_filter_uses_fuzzy_matching():
    filter_sql, values = sql.build_arxiv_filter_sql(
        categories=['cs', 'cs.LG'],
        organizations=[],
        date_range_start=0,
        date_range_end=99999999,
        min_date_range=0,
        max_date_range=99999999,
        article_alias='art',
    )

    assert 'ILIKE ANY' in filter_sql
    assert values == [['%cs%', '%cs.LG%']]


@pytest.mark.anyio
async def test_query_pubmed_tool_drops_corpus_name_category(monkeypatch):
    captured: dict = {}

    async def fake_query_pubmed(
        topic,
        max_results=0,
        config=None,
        agent_request=False,
        debug=False,
    ):
        del topic, max_results, agent_request, debug
        captured['config'] = config
        return []

    monkeypatch.setattr(tools, 'query_pubmed', fake_query_pubmed)

    await tools.query_pubmed_tool(
        ['microglial inflammation'],
        3,
        categories=['PubMed', 'Review'],
    )

    assert captured['config'].categories == ['Review']


@pytest.mark.anyio
async def test_query_pubmed_tool_normalizes_filter_start_date(monkeypatch):
    captured: dict = {}

    async def fake_query_pubmed(
        topic,
        max_results=0,
        config=None,
        agent_request=False,
        debug=False,
    ):
        del topic, max_results, agent_request, debug
        captured['config'] = config
        return []

    monkeypatch.setattr(tools, 'query_pubmed', fake_query_pubmed)

    await tools.query_pubmed_tool(
        ['microglial inflammation'],
        3,
        date_range_start=20260101,
        date_range_end=20260428,
    )

    assert captured['config'].date_range_start == 20260000
    assert captured['config'].date_range_end == 20260428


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
async def test_query_pubmed_embedding_failure_falls_back_to_bm25(
    monkeypatch,
):
    captured: dict = {}

    async def fake_text_encode(_value, query=False):
        del query
        raise RuntimeError('tei unavailable')

    def fake_template_hybrid_search_pubmed(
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

    monkeypatch.setattr(pubmed, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        pubmed,
        'template_hybrid_search_pubmed',
        fake_template_hybrid_search_pubmed,
    )
    monkeypatch.setattr(pubmed, 'execute_query', fake_execute_query)

    result = await pubmed.query_pubmed(
        ['glp-1 agonists', 'diabetes treatment'],
        max_results=2,
        config=pubmed.QueryConfigurationPubMed(
            refine_query=False,
            rerank=False,
            refresh=True,
        ),
    )

    assert result == []
    assert captured['vector'] is None
    assert captured['keywords'] == ['glp-1 agonists', 'diabetes treatment']


@pytest.mark.anyio
async def test_query_pubmed_uses_enriched_search_rows(monkeypatch):
    enqueue_calls = []

    async def fake_text_encode(_value, query=False):
        del query
        return [0.1, 0.2]

    def fake_template_hybrid_search_pubmed(*_args, **_kwargs):
        return 'SELECT enriched pubmed row', ()

    async def fake_execute_query(*_args, **_kwargs):
        return [{
            'id': 123,
            'pmid': 456,
            'pmcid': 123,
            'doi': '',
            'title': 'Example PubMed article',
            'abstract': 'Example abstract.',
            'introduction': '',
            'categories': ['Review'],
            'publish_date': 20250101,
            'pub_date_year': 2025,
            'pub_date_year_month': 202501,
            'pub_date_yyyymmdd': 20250101,
            'pub_date_first_day': None,
            'pub_date_last_day': None,
            'reference_count': 7,
            'citation_count': 11,
            'citation_score': 0,
            'impact_score': 0,
            'impact_meta': {},
            'journal': 'Example Journal',
            'authors': ['Grace Hopper'],
            'vector_distance': 0.2,
            'bm25_score': 1.0,
            'vector_sim': 0.9,
            'bm25_norm': 1.0,
            'fusion_score': 0.8,
        }]

    async def fail_get_meta(*_args, **_kwargs):
        raise AssertionError('query path should not refetch PubMed metadata')

    async def fake_upsert_cache(*_args, **_kwargs):
        return None

    monkeypatch.setattr(pubmed, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        pubmed,
        'template_hybrid_search_pubmed',
        fake_template_hybrid_search_pubmed,
    )
    monkeypatch.setattr(pubmed, 'execute_query', fake_execute_query)
    monkeypatch.setattr(pubmed, 'get_pubmed_article_info_by_id', fail_get_meta)
    monkeypatch.setattr(pubmed, 'upsert_cache_async', fake_upsert_cache)
    monkeypatch.setattr(
        pubmed,
        'request_markdown_priority_for_documents_soon',
        lambda documents: enqueue_calls.append(documents),
    )

    result = await pubmed.query_pubmed(
        ['example'],
        max_results=1,
        config=pubmed.QueryConfigurationPubMed(refresh=True),
    )

    assert result[0]['id'] == 'PMCID:PMC123'
    assert result[0]['citation_count'] == 11
    assert result[0]['extended']['reference_count'] == 7
    assert enqueue_calls == [result]


@pytest.mark.anyio
async def test_query_policy_tool_accepts_jurisdiction_filters(
    monkeypatch,
):
    captured: dict = {}

    async def fake_query_policy(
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

    monkeypatch.setattr(tools, 'query_policy', fake_query_policy)

    await tools.query_policy_tool(
        ['overtime rules', 'agricultural workers'],
        4,
        jurisdictions=['US-CA'],
    )

    assert captured['topic'] == ['overtime rules', 'agricultural workers']
    assert captured['max_results'] == 4
    assert captured['agent_request'] is True
    assert captured['config'].refine_query is False
    assert captured['config'].rerank is True
    assert captured['config'].jurisdictions == ['US-CA']


@pytest.mark.anyio
async def test_query_policy_list_topic_skips_refine_and_splits_query_paths(
    monkeypatch,
):
    captured: dict = {}

    async def fake_refine_query(_topic):
        raise AssertionError('list topic should not be refined')

    async def fake_text_encode(value, query=False):
        captured['embedding'] = (value, query)
        return [0.1, 0.2]

    def fake_template_hybrid_search_policy(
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

    monkeypatch.setattr(policy, 'refine_query', fake_refine_query)
    monkeypatch.setattr(policy, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        policy,
        'template_hybrid_search_policy',
        fake_template_hybrid_search_policy,
    )
    monkeypatch.setattr(policy, 'execute_query', fake_execute_query)

    config = policy.QueryConfigurationPolicy(
        refine_query=True,
        rerank=False,
        refresh=True,
    )
    result = await policy.query_policy(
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
async def test_query_policy_embedding_failure_falls_back_to_bm25(
    monkeypatch,
):
    captured: dict = {}

    async def fake_text_encode(_value, query=False):
        del query
        raise RuntimeError('tei unavailable')

    def fake_template_hybrid_search_policy(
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

    monkeypatch.setattr(policy, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        policy,
        'template_hybrid_search_policy',
        fake_template_hybrid_search_policy,
    )
    monkeypatch.setattr(policy, 'execute_query', fake_execute_query)

    result = await policy.query_policy(
        ['overtime rules', 'agricultural workers'],
        max_results=2,
        config=policy.QueryConfigurationPolicy(
            refine_query=False,
            rerank=False,
            refresh=True,
        ),
    )

    assert result == []
    assert captured['vector'] is None
    assert captured['keywords'] == ['overtime rules', 'agricultural workers']


def _policy_score_rows(
    jurisdiction_code: str,
    scores: list[float],
) -> list[dict]:
    return [
        {
            'doc_id': f'{jurisdiction_code.lower()}-{idx}',
            'jurisdiction_code': jurisdiction_code,
            'doc_title': f'{jurisdiction_code} policy {idx}',
            'description': f'{jurisdiction_code} description {idx}',
            'fusion_score': score,
        }
        for idx, score in enumerate(scores)
    ]


@pytest.mark.anyio
async def test_query_policy_normalizes_each_corpus_before_rerank(
    monkeypatch,
):
    captured: dict = {}
    rows_by_corpus = {
        'US-CA': _policy_score_rows(
            'US-CA',
            [100.0 - idx for idx in range(10)],
        ),
        'US-TX': _policy_score_rows(
            'US-TX',
            [10.0 - idx for idx in range(10)],
        ),
        'US-WA': _policy_score_rows(
            'US-WA',
            [1.0 - (idx * 0.1) for idx in range(10)],
        ),
    }

    async def fake_text_encode(value, query=False):
        captured['embedding'] = (value, query)
        return [0.1, 0.2]

    def fake_template_hybrid_search_policy(
        table_name,
        vector,
        keywords,
        **kwargs,
    ):
        del table_name, vector, keywords
        return kwargs['corpus'].public_code, ()

    async def fake_execute_query(sql, values, access_mode='read'):
        del values, access_mode
        return rows_by_corpus[sql]

    async def fake_rerank(query_text, documents):
        captured['rerank_query_text'] = query_text
        captured['rerank_documents'] = documents
        return [float(len(documents) - idx) for idx in range(len(documents))]

    async def fake_upsert_cache_async(*_args, **_kwargs):
        return None

    monkeypatch.setattr(policy, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        policy,
        'template_hybrid_search_policy',
        fake_template_hybrid_search_policy,
    )
    monkeypatch.setattr(policy, 'execute_query', fake_execute_query)
    monkeypatch.setattr(policy, 'rerank', fake_rerank)
    monkeypatch.setattr(policy, 'upsert_cache_async', fake_upsert_cache_async)

    config = policy.QueryConfigurationPolicy(
        refine_query=False,
        rerank=True,
        refresh=True,
    )
    result = await policy.query_policy(
        ['water rights', 'agency guidance'],
        max_results=3,
        config=config,
    )

    assert len(result) == 3
    assert captured['embedding'] == ('water rights, agency guidance', True)
    assert captured['rerank_query_text'] == 'water rights, agency guidance'
    assert len(captured['rerank_documents']) == 20
    assert any('US-CA' in doc for doc in captured['rerank_documents'])
    assert any('US-TX' in doc for doc in captured['rerank_documents'])
    assert any('US-WA' in doc for doc in captured['rerank_documents'])


@pytest.mark.anyio
async def test_query_policy_without_rerank_uses_normalized_corpus_scores(
    monkeypatch,
):
    rows_by_corpus = {
        'US-CA': _policy_score_rows(
            'US-CA',
            [100.0 - idx for idx in range(10)],
        ),
        'US-TX': _policy_score_rows(
            'US-TX',
            [10.0 - idx for idx in range(10)],
        ),
        'US-WA': _policy_score_rows(
            'US-WA',
            [1.0 - (idx * 0.1) for idx in range(10)],
        ),
    }

    async def fake_text_encode(_value, query=False):
        del query
        return [0.1, 0.2]

    def fake_template_hybrid_search_policy(
        table_name,
        vector,
        keywords,
        **kwargs,
    ):
        del table_name, vector, keywords
        return kwargs['corpus'].public_code, ()

    async def fake_execute_query(sql, values, access_mode='read'):
        del values, access_mode
        return rows_by_corpus[sql]

    async def fake_rerank(_query_text, _documents):
        raise AssertionError('rerank should not run')

    async def fake_upsert_cache_async(*_args, **_kwargs):
        return None

    monkeypatch.setattr(policy, 'text_encode', fake_text_encode)
    monkeypatch.setattr(
        policy,
        'template_hybrid_search_policy',
        fake_template_hybrid_search_policy,
    )
    monkeypatch.setattr(policy, 'execute_query', fake_execute_query)
    monkeypatch.setattr(policy, 'rerank', fake_rerank)
    monkeypatch.setattr(policy, 'upsert_cache_async', fake_upsert_cache_async)

    config = policy.QueryConfigurationPolicy(
        refine_query=False,
        rerank=False,
        refresh=True,
    )
    result = await policy.query_policy(
        ['water rights', 'agency guidance'],
        max_results=3,
        config=config,
    )

    assert [item['id'] for item in result] == [
        'Policy:US-CA:us-ca-0',
        'Policy:US-TX:us-tx-0',
        'Policy:US-WA:us-wa-0',
    ]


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
