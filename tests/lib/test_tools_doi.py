import pytest

import lib.tools as tools


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_get_meta_by_doi_merges_arxiv_and_pubmed(monkeypatch):
    async def fake_arxiv(identifier):
        assert identifier == 'doi:10.48550/arXiv.2411.01830'
        return {
            'id': 'arxiv:2411.01830',
            'doi': '10.48550/arXiv.2411.01830',
            'title': 'arXiv title',
            'authors': ['Alice', 'Bob'],
            'organizations': ['Arxiv Lab'],
            'categories': ['cs.AI'],
            'citation_count': 3,
            'url_ii': 'https://example.test/documents/arxiv:2411.01830',
            'url_markdown': (
                'https://example.test/api/markdown/plain/arxiv:2411.01830'
            ),
            'extended': {},
        }

    async def fake_pubmed(identifier):
        assert identifier == 'doi:10.48550/arXiv.2411.01830'
        return {
            'id': 'pubmed:PMC123',
            'doi': '10.48550/arXiv.2411.01830',
            'title': 'PubMed title',
            'authors': ['Bob', 'Carol'],
            'organizations': [],
            'categories': ['Review'],
            'citation_count': 9,
            'reference_count': 12,
            'url_ii': 'https://example.test/documents/pubmed:PMC123',
            'url_markdown': (
                'https://example.test/api/markdown/plain/pubmed:PMC123'
            ),
            'extended': {'pmid': '1', 'pmcid': '123'},
        }

    monkeypatch.setattr(tools, 'get_arxiv_paper_info_by_id', fake_arxiv)
    monkeypatch.setattr(tools, 'get_pubmed_article_info_by_id', fake_pubmed)

    record = await tools.get_meta_by_id('doi:10.48550/arXiv.2411.01830')

    assert record['id'] == 'arxiv:2411.01830'
    assert record['title'] == 'arXiv title'
    assert record['authors'] == ['Alice', 'Bob', 'Carol']
    assert record['categories'] == ['cs.AI', 'Review']
    assert record['citation_count'] == 9
    assert record['reference_count'] == 12
    assert 'id' not in record['extended']
    assert record['extended']['pmid'] == '1'
    assert record['extended']['pubmed_id'] == 'pubmed:PMC123'
    assert record['extended']['arxiv_id'] == 'arxiv:2411.01830'


@pytest.mark.anyio
async def test_get_meta_by_doi_falls_back_to_pubmed(monkeypatch):
    async def fake_arxiv(_identifier):
        return None

    async def fake_pubmed(_identifier):
        return {
            'id': 'pubmed:PMC123',
            'doi': '10.1000/example',
            'title': 'PubMed title',
            'authors': ['Alice'],
            'categories': [],
            'reference_count': 4,
            'extended': {'pmid': '1', 'pmcid': '123'},
        }

    monkeypatch.setattr(tools, 'get_arxiv_paper_info_by_id', fake_arxiv)
    monkeypatch.setattr(tools, 'get_pubmed_article_info_by_id', fake_pubmed)

    record = await tools.get_meta_by_id('doi:10.1000/example')

    assert record['id'] == 'pubmed:PMC123'
    assert record['title'] == 'PubMed title'
    assert record['reference_count'] == 4


@pytest.mark.anyio
async def test_get_markdown_by_doi_prefers_arxiv(monkeypatch):
    calls: list[str] = []

    async def fake_source_meta(_doi):
        return (
            {'id': 'arxiv:2411.01830'},
            {'id': 'pubmed:PMC123'},
        )

    async def fake_arxiv_markdown(identifier, force_fetch=False, fast=False):
        calls.append(f'arxiv:{identifier}:{force_fetch}:{fast}')
        return None, 'arxiv markdown'

    async def fake_pubmed_markdown(identifier, force_fetch=False, fast=False):
        calls.append(f'pubmed:{identifier}:{force_fetch}:{fast}')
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
        force_fetch=True,
    )

    assert url is None
    assert markdown == 'arxiv markdown'
    assert calls == ['arxiv:arxiv:2411.01830:True:False']


@pytest.mark.anyio
async def test_get_markdown_by_doi_falls_back_to_pubmed(monkeypatch):
    calls: list[str] = []

    async def fake_source_meta(_doi):
        return (
            {'id': 'arxiv:2411.01830'},
            {'id': 'pubmed:PMC123'},
        )

    async def fake_arxiv_markdown(identifier, force_fetch=False, fast=False):
        calls.append(f'arxiv:{identifier}:{force_fetch}:{fast}')
        return None, None

    async def fake_pubmed_markdown(identifier, force_fetch=False, fast=False):
        calls.append(f'pubmed:{identifier}:{force_fetch}:{fast}')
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
        'arxiv:arxiv:2411.01830:False:False',
        'pubmed:pubmed:PMC123:False:False',
    ]
