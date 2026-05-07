import pytest

import lib.tools as tools


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_get_meta_by_doi_merges_arxiv_and_pubmed(monkeypatch):
    enqueue_calls = []

    async def fake_arxiv(identifier):
        assert identifier == 'doi:10.48550/arXiv.2411.01830'
        return {
            'id': 'arXiv:2411.01830',
            'doi': '10.48550/arXiv.2411.01830',
            'title': 'arXiv title',
            'authors': ['Alice', 'Bob'],
            'organizations': ['Arxiv Lab'],
            'categories': ['cs.AI'],
            'url': 'https://example.test/documents/arXiv:2411.01830',
            'url_markdown': (
                'https://example.test/api/markdown/plain/arXiv:2411.01830'
            ),
            'citation_count': 3,
            'extended': {},
        }

    async def fake_pubmed(identifier):
        assert identifier == 'doi:10.48550/arXiv.2411.01830'
        return {
            'id': 'PMCID:PMC123',
            'doi': '10.48550/arXiv.2411.01830',
            'title': 'PubMed title',
            'authors': ['Bob', 'Carol'],
            'organizations': [],
            'categories': ['Review'],
            'url': 'https://example.test/documents/PMCID:PMC123',
            'url_markdown': (
                'https://example.test/api/markdown/plain/PMCID:PMC123'
            ),
            'extended': {
                'pmid': '1',
                'reference_count': 12,
            },
            'citation_count': 9,
        }

    monkeypatch.setattr(tools, 'get_arxiv_paper_info_by_id', fake_arxiv)
    monkeypatch.setattr(tools, 'get_pubmed_article_info_by_id', fake_pubmed)
    monkeypatch.setattr(
        tools,
        'request_markdown_priority_soon',
        lambda items: enqueue_calls.append(list(items)),
    )

    record = await tools.get_meta_by_id('doi:10.48550/arXiv.2411.01830')

    assert record['id'] == 'arXiv:2411.01830'
    assert record['title'] == 'arXiv title'
    assert record['authors'] == ['Alice', 'Bob', 'Carol']
    assert record['categories'] == ['cs.AI', 'Review']
    assert record['citation_count'] == 9
    assert 'citation_count' not in record['extended']
    assert 'reference_count' not in record
    assert record['extended']['reference_count'] == 12
    assert 'id' not in record['extended']
    assert record['extended']['pmid'] == '1'
    assert record['extended']['pubmed_id'] == 'PMCID:PMC123'
    assert record['extended']['arxiv_id'] == 'arXiv:2411.01830'
    assert [
        (item.unified_id, item.dataset, item.priority)
        for item in enqueue_calls[0]
    ] == [
        ('arXiv:2411.01830', 'arxiv', 0),
        ('PMCID:PMC123', 'pubmed', 0),
    ]


@pytest.mark.anyio
async def test_get_meta_by_doi_falls_back_to_pubmed(monkeypatch):
    enqueue_calls = []

    async def fake_arxiv(_identifier):
        return None

    async def fake_pubmed(_identifier):
        return {
            'id': 'PMCID:PMC123',
            'doi': '10.1000/example',
            'title': 'PubMed title',
            'authors': ['Alice'],
            'categories': [],
            'extended': {'pmid': '1', 'reference_count': 4},
        }

    monkeypatch.setattr(tools, 'get_arxiv_paper_info_by_id', fake_arxiv)
    monkeypatch.setattr(tools, 'get_pubmed_article_info_by_id', fake_pubmed)
    monkeypatch.setattr(
        tools,
        'request_markdown_priority_soon',
        lambda items: enqueue_calls.append(list(items)),
    )

    record = await tools.get_meta_by_id('doi:10.1000/example')

    assert record['id'] == 'PMCID:PMC123'
    assert record['title'] == 'PubMed title'
    assert 'reference_count' not in record
    assert record['extended']['reference_count'] == 4
    assert [
        (item.unified_id, item.dataset, item.priority)
        for item in enqueue_calls[0]
    ] == [('PMCID:PMC123', 'pubmed', 0)]


@pytest.mark.anyio
async def test_get_markdown_by_doi_prefers_arxiv(monkeypatch):
    calls: list[str] = []

    async def fake_source_meta(_doi):
        return (
            {'id': 'arXiv:2411.01830'},
            {'id': 'PMCID:PMC123'},
        )

    async def fake_arxiv_markdown(identifier, return_content=False, fast=False):
        calls.append(f'arxiv:{identifier}:{return_content}:{fast}')
        return None, 'arxiv markdown'

    async def fake_pubmed_markdown(identifier, return_content=False, fast=False):
        calls.append(f'pubmed_markdown:{identifier}:{return_content}:{fast}')
        return None, 'pubmed markdown'

    monkeypatch.setattr(tools, '_get_source_meta_by_doi', fake_source_meta)
    monkeypatch.setattr(tools, 'get_arxiv_markdown_content', fake_arxiv_markdown)
    monkeypatch.setattr(
        tools,
        'get_pubmed_markdown_content',
        fake_pubmed_markdown,
    )

    url, markdown = await tools.get_markdown_by_id(
        'doi:10.48550/arXiv.2411.01830',
        return_content=True,
    )

    assert url is None
    assert markdown == 'arxiv markdown'
    assert calls == ['arxiv:arXiv:2411.01830:True:False']


@pytest.mark.anyio
async def test_get_markdown_by_doi_falls_back_to_pubmed(monkeypatch):
    calls: list[str] = []

    async def fake_source_meta(_doi):
        return (
            {'id': 'arXiv:2411.01830'},
            {'id': 'PMCID:PMC123'},
        )

    async def fake_arxiv_markdown(identifier, return_content=False, fast=False):
        calls.append(f'arxiv:{identifier}:{return_content}:{fast}')
        return None, None

    async def fake_pubmed_markdown(identifier, return_content=False, fast=False):
        calls.append(f'pubmed_markdown:{identifier}:{return_content}:{fast}')
        return None, 'pubmed markdown'

    monkeypatch.setattr(tools, '_get_source_meta_by_doi', fake_source_meta)
    monkeypatch.setattr(tools, 'get_arxiv_markdown_content', fake_arxiv_markdown)
    monkeypatch.setattr(
        tools,
        'get_pubmed_markdown_content',
        fake_pubmed_markdown,
    )

    url, markdown = await tools.get_markdown_by_id('doi:10.1000/example')

    assert url is None
    assert markdown == 'pubmed markdown'
    assert calls == [
        'arxiv:arXiv:2411.01830:False:False',
        'pubmed_markdown:PMCID:PMC123:False:False',
    ]
