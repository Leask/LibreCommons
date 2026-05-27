import pytest

from lib.arxiv import get_arxiv_paper_info_by_id
from lib.db import clean_db
from lib.pubmed import get_pubmed_article_info_by_id


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture(autouse=True)
async def db_pool_cleanup():
    yield
    await clean_db()


@pytest.mark.anyio
async def test_arxiv_api_fetch():
    arxiv_id = '2512.01863'
    print(f'Testing arXiv ID: {arxiv_id}')

    arxiv_meta = await get_arxiv_paper_info_by_id(f'arxiv:{arxiv_id}')

    assert arxiv_meta is not None, 'arXiv Metadata should not be None'
    assert arxiv_meta['title'], 'arXiv Title should not be empty'
    assert arxiv_meta['abstract'], 'arXiv Abstract should not be empty'
    assert len(arxiv_meta['authors']) > 0
    assert arxiv_meta['url_source'] == f'https://arxiv.org/abs/{arxiv_id}'
    assert 'extended' in arxiv_meta
    assert 'id' not in arxiv_meta['extended']

    expected_arxiv_id = f'arXiv:{arxiv_id}'
    assert arxiv_meta['id'] == expected_arxiv_id
    assert arxiv_meta['url'].endswith(f'/documents/{expected_arxiv_id}')
    assert arxiv_meta['url_markdown'].endswith(
        f'/api/markdown/plain/{expected_arxiv_id}'
    )

    print(f"OK arXiv: {arxiv_meta['title'][:50]}...")
    print(arxiv_meta)


@pytest.mark.anyio
async def test_pubmed_api_fetch():
    pmid = '25533501'
    print(f'\nTesting PubMed ID: {pmid}')

    pubmed_meta = await get_pubmed_article_info_by_id(f'PMID:{pmid}')

    assert pubmed_meta is not None, 'PubMed Metadata should not be None'
    assert pubmed_meta['title'], 'PubMed Title should not be empty'
    assert pubmed_meta['abstract'], 'PubMed Abstract should not be empty'
    assert len(pubmed_meta['authors']) > 0
    assert 'nih.gov' in pubmed_meta['url_source']
    assert pubmed_meta['extended']['pmid'] == pmid

    expected_pubmed_ids = {
        'PMCID:PMC4299949',
        f'PMID:{pmid}',
    }
    assert pubmed_meta['id'] in expected_pubmed_ids
    assert pubmed_meta['url'].endswith(f"/documents/{pubmed_meta['id']}")
    assert pubmed_meta['url_markdown'].endswith(
        f"/api/markdown/plain/{pubmed_meta['id']}"
    )

    print(f"OK PubMed PMID: {pubmed_meta['title'][:50]}...")
    print(pubmed_meta)

    pmcid = '4299949'
    print(f'\nTesting PubMed PMCID: {pmcid}')
    unified_pmcid = f'PMCID:PMC{pmcid}'
    pubmed_meta_pmc = await get_pubmed_article_info_by_id(unified_pmcid)

    assert pubmed_meta_pmc is not None
    assert pubmed_meta_pmc['title']
    assert pubmed_meta_pmc['id'] == unified_pmcid
    assert pubmed_meta_pmc['url'].endswith(f'/documents/{unified_pmcid}')

    print(
        'OK PubMed PMCID: resolved to PMID '
        f"{pubmed_meta_pmc['extended']['pmid']}"
    )
    print(pubmed_meta_pmc)

    pubmed_meta_pm = await get_pubmed_article_info_by_id(f'PMID:{pmid}')
    assert pubmed_meta_pm is not None
    assert pubmed_meta_pm['id'] == pubmed_meta['id']


@pytest.mark.anyio
async def test_arxiv_api_fetch_by_doi():
    doi = '10.1109/ACCESS.2023.3329364'

    arxiv_meta = await get_arxiv_paper_info_by_id(f'doi:{doi}')

    assert arxiv_meta is not None
    assert arxiv_meta['id'] == 'arXiv:2311.03749'
    assert arxiv_meta['doi'] == doi


@pytest.mark.anyio
async def test_arxiv_batch_ids():
    ids = [
        '2411.01830',
        '2501.01234',
        '2104.09824',
        'hep-th/9901001',
        '9108001',
    ]

    print(f'\nTesting batch of {len(ids)} arXiv IDs...')
    failures = []

    for paper_id in ids:
        unified_id = f'arXiv:{paper_id}'
        print(f'Fetching {unified_id}...')
        try:
            meta = await get_arxiv_paper_info_by_id(unified_id)
        except Exception as exc:
            failures.append(f'{unified_id}: {exc}')
            continue
        if not meta:
            failures.append(f'{unified_id}: returned None')
            continue
        print(f"OK {unified_id}: {meta.get('title', 'No Title')[:50]}...")

    assert failures == []
